using System.Globalization;
using System.IO;
using System.Security;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Threading;
using Microsoft.Win32;

namespace Aura.Wpf;

public partial class SettingsView : UserControl
{
    private const int GameCategory = 0;
    private const int ExecutionCategory = 1;
    private const int BridgeCategory = 2;
    private const int AppearanceCategory = 3;
    private const int UpdateCategory = 4;

    private readonly DesktopSession _session;
    private readonly DispatcherTimer _bridgeTimer;
    private readonly DispatcherTimer _saveFeedbackTimer;
    private SettingsForm? _savedForm;
    private bool _active;
    private bool _applyingForm;
    private bool _readingSettings;
    private bool _refreshRequested;
    private bool _saving;
    private bool _locating;
    private bool _updatingBridge;
    private bool _readingBridge;
    private bool _reinstallingBridge;
    private bool _savedBridge;
    private bool _settingsReadFailed;

    internal SettingsView(DesktopSession session, DesktopUpdateCoordinator update)
    {
        _session = session;
        _update = update;
        InitializeComponent();
        _bridgeTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(5) };
        _bridgeTimer.Tick += async (_, _) => await RefreshBridgeAsync();
        _saveFeedbackTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(3) };
        _saveFeedbackTimer.Tick += (_, _) => ShowSettingsNotice("");
        InitializeAppearance();
        InitializeSettingsSearch();
        _update.Changed += SyncUpdate;
        SyncUpdate();
        _session.Subscribe(Receive, "state", "bridge_status");
        _session.ConfigSaved += ConfigSaved;
        GamePath.TextChanged += (_, _) =>
        {
            ShowDetection("");
            DraftChanged();
        };
        TargetExecutablePath.TextChanged += (_, _) => DraftChanged();
        foreach (var field in new[] { WindowTimeout, SettleRounds, CloseTimeout, TradeTimeout })
            field.Edited += DraftChanged;
        foreach (var toggle in new[] { LaunchIfNeeded, CloseOnFailure })
        {
            toggle.Checked += (_, _) => DraftChanged();
            toggle.Unchecked += (_, _) => DraftChanged();
        }
        CloseMode.SelectionChanged += (_, _) => DraftChanged();
        foreach (var box in new[] { StartShortcut, StopShortcut })
        {
            box.Changed += DraftChanged;
            box.RecordingChanged += OnRecordingChanged;
        }
        UseBridge.Checked += BridgeToggled;
        UseBridge.Unchecked += BridgeToggled;
        Categories.SelectionChanged += CategoryChanged;
        SelectCategory(GameCategory);
        SyncControls();
    }

    internal event Action<bool>? RecordingChanged;
    internal Func<string, string, Action>? BindHotkeys { get; set; }
    internal bool IsRecording => StartShortcut.IsRecording || StopShortcut.IsRecording;

    internal void ShowHotkeyStatus(string text, bool error = false) =>
        SetNote(HotkeyStatus, text, error ? "ErrorBrush" : "CaptionBrush");

    internal async void Activate(int? category = null)
    {
        if (category is int index && index is >= GameCategory and <= UpdateCategory)
        {
            SettingsSearch.Clear();
            SelectCategory(index);
        }
        if (_active)
            return;

        _active = true;
        _bridgeTimer.Start();
        await RequestSettingsAsync();
        await RefreshBridgeAsync();
    }

    internal void Deactivate()
    {
        _active = false;
        _focusRequest++;
        _bridgeTimer.Stop();
        StartShortcut.Cancel();
        StopShortcut.Cancel();
    }

    private void InitializeAppearance()
    {
        var appearance = (Application.Current as App)?.Appearance ?? AppearanceSettings.Default;
        AppearanceTheme.SelectedValue = appearance.Theme;
        AppearanceFontSize.SelectedValue = appearance.BodySize.ToString(CultureInfo.InvariantCulture);
        ShowAppearanceSize(appearance.BodySize);
        AppearanceTheme.SelectionChanged += AppearanceChanged;
        AppearanceFontSize.SelectionChanged += AppearanceChanged;
    }

    private void AppearanceChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!ReferenceEquals(sender, e.Source) || Application.Current is not App app ||
            AppearanceTheme.SelectedValue is not string theme ||
            !int.TryParse(AppearanceFontSize.SelectedValue as string, NumberStyles.None,
                CultureInfo.InvariantCulture, out var bodySize))
            return;

        var appearance = AppearanceSettings.FromChoices(theme, bodySize);
        if (appearance == app.Appearance)
            return;

        // A pointer selection commits while the dropdown is still open.
        var reveal = PointerNavigation && sender is ComboBox { IsDropDownOpen: true };
        app.ApplyAppearance(appearance);
        ShowAppearanceSize(appearance.BodySize);
        SaveAppearance(appearance);

        if (reveal && SurfaceMotion.Enabled)
            SurfaceMotion.Reveal(AppearancePreviewCard);
        else
            SurfaceMotion.EndReveal(AppearancePreviewCard);
    }

    private void ShowAppearanceSize(int bodySize) =>
        SetNote(AppearanceFontSizeStatus, $"正文预览 · {bodySize} DIP");

    private void RetryAppearanceClicked(object sender, RoutedEventArgs e)
    {
        if (Application.Current is App app)
            SaveAppearance(app.Appearance);
    }

    private void SaveAppearance(AppearanceSettings appearance)
    {
        try
        {
            appearance.Save(_session.RootPath);
            if (AppearanceRetry.IsKeyboardFocused)
                AppearanceTheme.Focus();
            AppearanceSaveIssue.Visibility = Visibility.Collapsed;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or SecurityException)
        {
            AppearanceSaveIssue.Visibility = Visibility.Visible;
            AppearanceFeedback.ToolTip = error.Message;
            const string message = "外观已应用。保存失败，请确认 user-data/wpf-appearance.json 可写后重试。";
            if (AppearanceFeedback.Text == message)
                Announce(AppearanceFeedback);
            else
                SetNote(AppearanceFeedback, message, "ErrorBrush");
        }
    }

    private async void ConfigSaved(string section)
    {
        if (section is "game" or "settings" or "workflow" or "trade")
            await RequestSettingsAsync();
    }

    private async void ReloadClicked(object sender, RoutedEventArgs e) => await RequestSettingsAsync();

    private Task RequestSettingsAsync()
    {
        _refreshRequested = true;
        return RefreshSettingsAsync();
    }

    private async Task RefreshSettingsAsync()
    {
        if (_readingSettings || !_refreshRequested || !_active || _saving || _updatingBridge || IsRecording ||
            _session.IsShuttingDown)
            return;

        _readingSettings = true;
        if (_savedForm is null)
            ShowSettingsNotice("正在读取设置…");
        SyncControls();
        try
        {
            do
            {
                _refreshRequested = false;
                var values = await ReadSettingsAsync();
                // Applying the snapshot must not interrupt a recording started during the read.
                if (IsRecording)
                {
                    _refreshRequested = true;
                    return;
                }

                bool firstRead = _savedForm is null;
                int previousPending = PendingChanges;
                MergeSavedValues(values);
                if (firstRead || previousPending != PendingChanges)
                    ShowDraftStatus();
                if (firstRead || _settingsReadFailed)
                {
                    _settingsReadFailed = false;
                    ShowSettingsNotice("");
                }
            } while (_refreshRequested && _active && !_session.IsShuttingDown);
        }
        catch (Exception error)
        {
            _settingsReadFailed = true;
            ShowSettingsNotice(_session.ConnectionFailed ? _session.RuntimeBlockReason : $"无法读取设置：{error.Message}", "ErrorBrush");
            if (_active && !_session.IsShuttingDown)
                _session.ReportError("读取设置失败", error);
        }
        finally
        {
            _readingSettings = false;
            SyncControls();
        }
    }

    private async Task<JsonObject> ReadSettingsAsync()
    {
        var response = await _session.CallAsync("get_config", new { section = "settings" });
        return response["value"] as JsonObject
            ?? throw new DesktopProtocolException("后台未返回设置。");
    }

    private SettingsForm FormValues() => new(
        GamePath.Text.Trim(), TargetExecutablePath.Text.Trim(), LaunchIfNeeded.IsChecked == true,
        WindowTimeout.ValueText, SettleRounds.ValueText,
        CloseMode.SelectedIndex == 0, CloseTimeout.ValueText, CloseOnFailure.IsChecked == true,
        TradeTimeout.ValueText, StartShortcut.Shortcut, StopShortcut.Shortcut);

    private void MergeSavedValues(JsonObject values, bool keepEdits = true)
    {
        var latest = SettingsForm.From(values);
        var draft = keepEdits && _savedForm is { } previous ? FormValues().Rebase(previous, latest) : latest;
        _savedForm = latest;
        _savedBridge = ShellJson.Flag(values, "use_input_bridge");
        ApplyForm(draft);
    }

    private void ApplyForm(SettingsForm form)
    {
        _applyingForm = true;
        try
        {
            if (GamePath.Text.Trim() != form.GamePath)
                GamePath.Text = form.GamePath;
            if (TargetExecutablePath.Text.Trim() != form.TargetExecutablePath)
                TargetExecutablePath.Text = form.TargetExecutablePath;
            LaunchIfNeeded.IsChecked = form.LaunchIfNeeded;
            WindowTimeout.SetText(form.WindowTimeout);
            SettleRounds.SetText(form.SettleRounds);
            CloseMode.SelectedIndex = form.ForceAfterTimeout ? 0 : 1;
            CloseTimeout.SetText(form.CloseTimeout);
            CloseOnFailure.IsChecked = form.CloseOnFailure;
            TradeTimeout.SetText(form.TradeTimeout);
            StartShortcut.SetShortcut(form.StartShortcut);
            StopShortcut.SetShortcut(form.StopShortcut);
            UseBridge.IsChecked = _savedBridge;
        }
        finally
        {
            _applyingForm = false;
        }
    }

    private int PendingChanges
    {
        get
        {
            if (_savedForm is not { } saved)
                return 0;
            var patch = FormValues().ChangesFrom(saved);
            return patch["hotkeys"] is JsonObject keys ? patch.Count - 1 + keys.Count : patch.Count;
        }
    }

    private void DraftChanged()
    {
        if (_applyingForm || _saving || _savedForm is null)
            return;
        if (_saveFeedbackTimer.IsEnabled)
            ShowSettingsNotice("");
        bool opening = SaveBar.Visibility != Visibility.Visible && PendingChanges > 0;
        ShowDraftStatus();
        SyncControls();
        if (opening)
        {
            Announce(SaveResult);
            if (PointerNavigation)
                SurfaceMotion.Reveal(SaveBar);
        }
    }

    private void ShowDraftStatus()
    {
        int pending = PendingChanges;
        SetNote(SaveResult, pending > 0 ? $"{pending} 项更改待保存" : "");
    }

    private void ShowSettingsNotice(string text, string brush = "CaptionBrush", bool brief = false, bool reveal = false)
    {
        _saveFeedbackTimer.Stop();
        SettingsNotice.Visibility = text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        SetNote(SettingsFeedback, text, brush);
        if (reveal)
            SurfaceMotion.Reveal(SettingsNotice);
        if (brief)
            _saveFeedbackTimer.Start();
    }

    private async void OnRecordingChanged()
    {
        RecordingChanged?.Invoke(IsRecording);
        SyncControls();
        await RefreshSettingsAsync();
    }

    private void DiscardClicked(object sender, RoutedEventArgs e)
    {
        if (!DiscardButton.IsEnabled || _savedForm is not { } saved)
            return;
        bool reveal = PointerNavigation;
        if (DiscardButton.IsKeyboardFocused)
            SettingsSearch.Focus();
        ApplyForm(saved);
        SyncControls();
        if (!_settingsReadFailed)
            ShowSettingsNotice("已放弃更改。", brief: true, reveal: reveal);
    }

    private async void CategoryChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!ReferenceEquals(sender, e.Source))
            return;
        if (!_selectingCategory)
        {
            _focusRequest++;
            if (_active && PointerNavigation && Categories.SelectedContent is FrameworkElement content)
            {
                _ = Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
                {
                    if (ReferenceEquals(Categories.SelectedContent, content))
                        SurfaceMotion.Reveal(content);
                }));
            }
        }
        if (Categories.SelectedIndex != ExecutionCategory)
        {
            StartShortcut.Cancel();
            StopShortcut.Cancel();
        }
        SyncControls();
        await RefreshBridgeAsync();
    }

    private async void SaveClicked(object sender, RoutedEventArgs e)
    {
        if (!SaveButton.IsEnabled || _savedForm is not { } initialBaseline)
            return;

        bool reveal = PointerNavigation;
        _saving = true;
        SetNote(SaveResult, "正在保存设置…");
        SyncControls();
        Action? undoHotkeys = null;
        try
        {
            var initial = FormValues();
            // Read the current counterpart before registering an edited shortcut.
            if (initial.StartShortcut != initialBaseline.StartShortcut || initial.StopShortcut != initialBaseline.StopShortcut)
                MergeSavedValues(await ReadSettingsAsync());

            if (_session.IsShuttingDown)
                return;

            var draft = FormValues();
            var changed = draft.ChangesFrom(_savedForm!);
            foreach (var (key, field, category, expander) in new (string, SettingsNumberBox, int, Expander?)[]
            {
                ("window_timeout_sec", WindowTimeout, GameCategory, StartupAdvanced),
                ("max_settle_rounds", SettleRounds, GameCategory, StartupAdvanced),
                ("graceful_timeout_sec", CloseTimeout, GameCategory, null),
                ("arrival_timeout_seconds", TradeTimeout, ExecutionCategory, ExecutionAdvanced)
            })
            {
                if (!changed.ContainsKey(key))
                    continue;
                if (!field.TryRead(out var number))
                {
                    OpenSetting(category, field, expander);
                    SetNote(SaveResult, $"「{AutomationProperties.GetName(field)}」须为 {field.Minimum}–{field.Maximum} 的整数。", "WarningBrush");
                    return;
                }
                changed[key] = key == "arrival_timeout_seconds" ? number * 60 : number;
            }

            var pathChanged = changed.ContainsKey("executable_path");
            if (pathChanged && draft.GamePath.Length > 0)
            {
                var path = await ValidatePathAsync(draft.GamePath);
                if (path.Length == 0)
                {
                    OpenSetting(GameCategory, GamePath);
                    ShowDetection("请选择有效的雷索纳斯.exe。", "WarningBrush");
                    SetNote(SaveResult, "检查游戏路径后再保存。", "WarningBrush");
                    return;
                }
                changed["executable_path"] = path;
            }
            if (_session.IsShuttingDown)
                return;

            bool hasHotkeys = changed.ContainsKey("hotkeys");
            if (hasHotkeys)
            {
                try
                {
                    undoHotkeys = BindHotkeys?.Invoke(draft.StartShortcut, draft.StopShortcut);
                }
                catch (Exception error) when (error is ArgumentException or InvalidOperationException)
                {
                    bool startChanged = draft.StartShortcut != _savedForm!.StartShortcut;
                    OpenSetting(ExecutionCategory, startChanged ? StartShortcut : StopShortcut);
                    SetNote(SaveResult, $"快捷键未保存：{error.Message}", "ErrorBrush");
                    return;
                }
            }

            if (changed.Count == 0)
            {
                ShowDraftStatus();
                return;
            }
            var response = await _session.CallAsync("save_config", new { section = "settings", value = changed });
            undoHotkeys = null;
            var saved = response["value"] as JsonObject
                ?? throw new DesktopProtocolException("后台未返回已保存的设置。");
            MergeSavedValues(saved, keepEdits: false);
            _settingsReadFailed = false;
            ShowSettingsNotice("设置已保存。", "SuccessBrush", brief: true, reveal: reveal);
            if (pathChanged)
                ShowDetection(_savedForm!.GamePath.Length > 0 ? "路径已保存。" : "已清除游戏路径。", "SuccessBrush");

            var savedForm = _savedForm!;
            if (hasHotkeys && !_session.IsShuttingDown &&
                (draft.StartShortcut != savedForm.StartShortcut || draft.StopShortcut != savedForm.StopShortcut))
            {
                try
                {
                    BindHotkeys?.Invoke(savedForm.StartShortcut, savedForm.StopShortcut);
                }
                catch (Exception error) when (error is ArgumentException or InvalidOperationException)
                {
                    SettingsSearch.Clear();
                    SelectCategory(ExecutionCategory);
                    ShowHotkeyStatus($"全局快捷键未生效：{error.Message}", true);
                    ShowSettingsNotice("设置已保存，快捷键注册失败。", "WarningBrush");
                }
            }
        }
        catch (Exception error)
        {
            var rollback = "";
            try
            {
                undoHotkeys?.Invoke();
            }
            catch (Exception restoreFailure)
            {
                rollback = $" 原快捷键恢复失败：{restoreFailure.Message}";
                ShowHotkeyStatus(rollback.TrimStart(), true);
            }
            var message = $"设置保存失败：{error.Message}{rollback}";
            if (PendingChanges > 0)
                SetNote(SaveResult, message, "ErrorBrush");
            else
                ShowSettingsNotice(message, "ErrorBrush");
            if (_active && !_session.IsShuttingDown)
                _session.ReportError("保存设置失败", error);
        }
        finally
        {
            _saving = false;
            SyncControls();
            await RefreshSettingsAsync();
        }
    }

    private async void BrowseClicked(object sender, RoutedEventArgs e)
    {
        if (!BrowseButton.IsEnabled)
            return;
        var browse = new OpenFileDialog
        {
            Title = "选择游戏程序", Filter = "程序 (*.exe)|*.exe|所有文件 (*)|*.*", CheckFileExists = true
        };
        try
        {
            browse.InitialDirectory = Path.GetDirectoryName(GamePath.Text.Trim().Trim('"')) ?? "";
            if (browse.ShowDialog(Window.GetWindow(this)) == true)
            {
                GamePath.Text = browse.FileName;
                await DetectPathAsync();
            }
        }
        catch (Exception error)
        {
            ShowDetection($"无法选择游戏程序：{error.Message}", "ErrorBrush");
        }
    }

    private void TargetBrowseClicked(object sender, RoutedEventArgs e)
    {
        if (!TargetBrowseButton.IsEnabled)
            return;
        var browse = new OpenFileDialog
        {
            Title = "选择要连接的游戏程序", Filter = "程序 (*.exe)|*.exe", CheckFileExists = true
        };
        try
        {
            browse.InitialDirectory = Path.GetDirectoryName(TargetExecutablePath.Text.Trim().Trim('"')) ?? "";
            if (browse.ShowDialog(Window.GetWindow(this)) == true)
                TargetExecutablePath.Text = browse.FileName;
        }
        catch (Exception error)
        {
            ShowSettingsNotice($"无法选择连接目标：{error.Message}", "ErrorBrush");
        }
    }

    private async void DetectClicked(object sender, RoutedEventArgs e) => await DetectPathAsync();

    private async Task DetectPathAsync()
    {
        if (!DetectButton.IsEnabled)
            return;
        _locating = true;
        SyncControls();
        var entered = GamePath.Text.Trim();
        try
        {
            ShowDetection("正在检测…");
            string path;
            int count = 0;
            if (entered.Length > 0)
            {
                path = await ValidatePathAsync(entered);
            }
            else
            {
                var response = await _session.CallAsync("detect_executable");
                var matches = (response["matches"] ?? response["paths"]) as JsonArray;
                path = ShellJson.First(ShellJson.Text(response, "path"), ShellJson.Text(matches?.FirstOrDefault()));
                count = ShellJson.Integer(response, "count", matches?.Count ?? (path.Length == 0 ? 0 : 1));
            }
            if (_session.IsShuttingDown || entered != GamePath.Text.Trim())
                return;
            if (path.Length == 0)
            {
                ShowDetection(entered.Length == 0 ? "未在注册表找到游戏，请用「浏览…」选择。" : "请选择有效的雷索纳斯.exe。",
                    "WarningBrush");
                return;
            }
            GamePath.Text = path;
            var found = count > 1 ? $"找到 {count} 个安装记录，已选用第一个。" : "路径有效。";
            var saved = path == _savedForm?.GamePath ? "已保存此路径。" : "保存设置后生效。";
            ShowDetection($"{found}{saved}", "SuccessBrush");
        }
        catch (Exception error)
        {
            if (entered == GamePath.Text.Trim())
                ShowDetection($"检测游戏程序失败：{error.Message}", "ErrorBrush");
        }
        finally
        {
            _locating = false;
            SyncControls();
        }
    }

    private void ShowDetection(string text, string brush = "CaptionBrush")
    {
        Detection.Visibility = text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        SetNote(Detection, text, brush);
    }

    private async Task<string> ValidatePathAsync(string path)
    {
        var response = await _session.CallAsync("validate_executable", new { path });
        return ShellJson.Text(response, "path");
    }

    private void Receive(JsonObject message)
    {
        var type = ShellJson.Text(message, "event");
        if (type == "state")
            SyncControls();
        if (type == "bridge_status" && message["data"] is JsonObject status)
            DisplayBridge(status);
    }

    private void SyncControls()
    {
        var pending = PendingChanges > 0;
        var canEdit = _savedForm is not null && !_saving;
        var state = _session.LastState;
        var active = ShellJson.Flag(state, "busy") || ShellJson.Flag(state, "workflow_active");
        var targetChangeBlocked = active && _savedForm?.TargetExecutablePath != TargetExecutablePath.Text.Trim();
        GamePage.IsEnabled = canEdit;
        ExecutionPage.IsEnabled = canEdit;
        BrowseButton.IsEnabled = DetectButton.IsEnabled = canEdit && !_locating;
        TargetExecutablePath.IsEnabled = TargetBrowseButton.IsEnabled = canEdit && !active;
        SaveButton.IsEnabled = canEdit && pending && !_readingSettings && !_updatingBridge && !_locating &&
                               !IsRecording && !targetChangeBlocked;
        DiscardButton.IsEnabled = canEdit && pending && !_locating && !IsRecording;
        ReloadButton.Visibility = _settingsReadFailed && !_session.ConnectionFailed ? Visibility.Visible : Visibility.Collapsed;
        ReloadButton.IsEnabled = !_readingSettings && !_saving && !_updatingBridge;
        SaveBar.Visibility = pending ? Visibility.Visible : Visibility.Collapsed;

        UseBridge.IsEnabled = _savedForm is not null && !active && !_readingSettings && !_saving &&
                              !_reinstallingBridge && !_updatingBridge;
        BridgeReinstall.IsEnabled = UseBridge.IsEnabled && _session.RuntimeBlockReason.Length == 0;
        BridgeRefresh.IsEnabled = !_readingBridge && !_reinstallingBridge;
        var busyVisibility = active ? Visibility.Visible : Visibility.Collapsed;
        if (BridgeBusy.Visibility != busyVisibility)
        {
            BridgeBusy.Visibility = busyVisibility;
            if (active)
                Announce(BridgeBusy);
        }
    }

    private async void BridgeToggled(object sender, RoutedEventArgs e)
    {
        if (_applyingForm || _savedForm is null || _updatingBridge)
            return;
        if (!UseBridge.IsEnabled)
        {
            _applyingForm = true;
            UseBridge.IsChecked = _savedBridge;
            _applyingForm = false;
            return;
        }
        var enabled = UseBridge.IsChecked == true;
        _updatingBridge = true;
        BridgeNote("正在保存桥接设置…");
        SyncControls();
        try
        {
            if (enabled)
            {
                MessageBox.Show(Window.GetWindow(this),
                    "使用桥接输入器有违规风险，请自行判断。\n\n切换后立即保存，下一次桥接任务会自动加载输入器。"
                    + "如果游戏中仍加载着不支持热更新的旧版桥接器，需要重启游戏。",
                    "桥接输入器风险提示", MessageBoxButton.OK, MessageBoxImage.Warning);
            }
            var response = await _session.CallAsync("save_config",
                new { section = "game", value = new { use_input_bridge = enabled } });
            _savedBridge = ShellJson.Flag(response["value"] as JsonObject, "use_input_bridge", enabled);
            UseBridge.IsChecked = _savedBridge;
            BridgeNote(_savedBridge ? "已开启，下次任务生效。" : "已关闭，下次任务生效。", "SuccessBrush");
        }
        catch (Exception error)
        {
            UseBridge.IsChecked = _savedBridge;
            BridgeNote($"桥接设置保存失败：{error.Message}", "ErrorBrush");
        }
        finally
        {
            _updatingBridge = false;
            SyncControls();
            await RefreshSettingsAsync();
        }
    }

    private async void RefreshClicked(object sender, RoutedEventArgs e) => await RefreshBridgeAsync();

    private async Task RefreshBridgeAsync()
    {
        if (!_active || Categories.SelectedIndex != BridgeCategory || _readingBridge || _reinstallingBridge
            || _session.IsShuttingDown)
            return;
        _readingBridge = true;
        SyncControls();
        try
        {
            DisplayBridge(await _session.CallAsync("bridge_status"));
        }
        catch (Exception error)
        {
            SetNote(BridgeStatus, $"无法读取桥接器状态：{BridgeError(error.Message)}", "ErrorBrush");
        }
        finally
        {
            _readingBridge = false;
            SyncControls();
        }
    }

    private async void ReinstallClicked(object sender, RoutedEventArgs e)
    {
        if (!BridgeReinstall.IsEnabled)
            return;
        _reinstallingBridge = true;
        SyncControls();
        BridgeNote("正在重装桥接器…");
        try
        {
            var response = await _session.CallAsync("bridge_reinstall");
            if (response.ContainsKey("ok") && !ShellJson.Flag(response, "ok"))
                throw new DesktopCommandException(ShellJson.First(ShellJson.Text(response, "error"), "桥接宿主未加载。"));
            if (response.ContainsKey("state"))
                DisplayBridge(response);
            BridgeNote("已加载本包的桥接宿主。", "SuccessBrush");
        }
        catch (Exception error)
        {
            BridgeNote($"重装失败：{BridgeError(error.Message)}", "ErrorBrush");
        }
        finally
        {
            _reinstallingBridge = false;
            SyncControls();
        }
        await RefreshBridgeAsync();
    }

    private void DisplayBridge(JsonObject payload)
    {
        var (label, brush) = ShellJson.Text(payload, "state") switch
        {
            "no_game" => ("未找到游戏窗口", "CaptionBrush"),
            "not_detected" => ("未检测到桥接器", "CaptionBrush"),
            "bootstrap_only" => ("引导器已加载，运行模块待加载", "CaptionBrush"),
            "starting" => ("运行模块正在初始化", "CaptionBrush"),
            "ready" => ("桥接器已加载，可用", "SuccessBrush"),
            "update_available" => ("宿主可热更新，重装桥接器或下次运行任务时生效", "CaptionBrush"),
            "capture_unsupported" => ("已加载，当前配置不支持桥接截图", "WarningBrush"),
            "transition" => ("桥接器正在加载或卸载", "CaptionBrush"),
            "failed" => ("桥接器初始化失败", "ErrorBrush"),
            "restart_required" => ("游戏中的桥接器版本较旧，请重启游戏", "WarningBrush"),
            "unreachable" => ("无法读取桥接器状态", "ErrorBrush"),
            _ => ("桥接器状态未知", "CaptionBrush")
        };
        var error = ShellJson.Text(payload, "error");
        SetNote(BridgeStatus, error.Length > 0 ? $"{label}。{BridgeError(error)}" : label,
            error.Length > 0 && brush == "CaptionBrush" ? "WarningBrush" : brush);
        var loaded = ShellJson.Text(payload, "host_hash");
        var bundled = ShellJson.Text(payload, "bundled_hash");
        var comparison = bundled.Length == 0 ? "" : loaded == bundled ? "（与本包一致）" : "（与本包不同）";
        BridgeLoaded.Text = loaded.Length == 0 ? "未加载" : loaded[..Math.Min(12, loaded.Length)] + comparison;
        BridgeLoaded.ToolTip = loaded;
        BridgeBundled.Text = bundled.Length == 0 ? "无法读取" : bundled[..Math.Min(12, bundled.Length)];
        BridgeBundled.ToolTip = ShellJson.First(bundled, ShellJson.Text(payload, "bundle_error"));
    }

    private void BridgeNote(string text, string brush = "CaptionBrush")
    {
        BridgeFeedback.Visibility = Visibility.Visible;
        SetNote(BridgeFeedback, text, brush);
    }

    private static string BridgeError(string message)
    {
        if (message.Contains("No profile matches GameAssembly, UnityPlayer and metadata fingerprints", StringComparison.Ordinal))
            return "当前游戏客户端与桥接器配置不匹配。如果刚更新过桥接器，请重启游戏后再试。";
        const string prefix = "TargetRuntimeError: ";
        return message.StartsWith(prefix, StringComparison.Ordinal) ? message[prefix.Length..] : message;
    }

    private static void SetNote(TextBlock block, string text, string brush = "CaptionBrush")
    {
        block.SetResourceReference(TextBlock.ForegroundProperty, brush);
        if (block.Text == text)
            return;
        block.Text = text;
        Announce(block);
    }

    private static void Announce(TextBlock block)
    {
        if (block.IsVisible && AutomationPeer.ListenerExists(AutomationEvents.LiveRegionChanged))
            UIElementAutomationPeer.CreatePeerForElement(block)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private sealed record SettingsForm(string GamePath, string TargetExecutablePath, bool LaunchIfNeeded,
        string WindowTimeout, string SettleRounds, bool ForceAfterTimeout, string CloseTimeout, bool CloseOnFailure, string TradeTimeout,
        string StartShortcut, string StopShortcut)
    {
        internal static SettingsForm From(JsonObject values)
        {
            var hotkeys = values["hotkeys"] as JsonObject;
            return new(
                ShellJson.Text(values, "executable_path"),
                ShellJson.Text(values, "target_executable_path"),
                ShellJson.Flag(values, "launch_if_not_running", true),
                Number(ShellJson.Integer(values, "window_timeout_sec", 90), 1, 600),
                Number(ShellJson.Integer(values, "max_settle_rounds", 300), 1, 3600),
                ShellJson.Flag(values, "force_after_timeout", true),
                Number(ShellJson.Integer(values, "graceful_timeout_sec", 10), 0, 120),
                ShellJson.Flag(values, "close_on_failure"),
                Number(ShellJson.Integer(values, "arrival_timeout_seconds", 3600) / 60, 1, 240),
                Shortcut(ShellJson.Text(hotkeys, "start")),
                Shortcut(ShellJson.Text(hotkeys, "stop")));

            static string Number(int value, int minimum, int maximum) =>
                Math.Clamp(value, minimum, maximum).ToString(CultureInfo.InvariantCulture);

            static string Shortcut(string value)
            {
                try { return DesktopShortcut.Parse(value).Text; }
                catch (ArgumentException) { return value; }
            }
        }

        internal SettingsForm Rebase(SettingsForm baseline, SettingsForm latest) => new(
            GamePath == baseline.GamePath ? latest.GamePath : GamePath,
            TargetExecutablePath == baseline.TargetExecutablePath ? latest.TargetExecutablePath : TargetExecutablePath,
            LaunchIfNeeded == baseline.LaunchIfNeeded ? latest.LaunchIfNeeded : LaunchIfNeeded,
            WindowTimeout == baseline.WindowTimeout ? latest.WindowTimeout : WindowTimeout,
            SettleRounds == baseline.SettleRounds ? latest.SettleRounds : SettleRounds,
            ForceAfterTimeout == baseline.ForceAfterTimeout ? latest.ForceAfterTimeout : ForceAfterTimeout,
            CloseTimeout == baseline.CloseTimeout ? latest.CloseTimeout : CloseTimeout,
            CloseOnFailure == baseline.CloseOnFailure ? latest.CloseOnFailure : CloseOnFailure,
            TradeTimeout == baseline.TradeTimeout ? latest.TradeTimeout : TradeTimeout,
            StartShortcut == baseline.StartShortcut ? latest.StartShortcut : StartShortcut,
            StopShortcut == baseline.StopShortcut ? latest.StopShortcut : StopShortcut);

        internal JsonObject ChangesFrom(SettingsForm baseline)
        {
            var patch = new JsonObject();
            if (GamePath != baseline.GamePath) patch["executable_path"] = GamePath;
            if (TargetExecutablePath != baseline.TargetExecutablePath) patch["target_executable_path"] = TargetExecutablePath;
            if (LaunchIfNeeded != baseline.LaunchIfNeeded) patch["launch_if_not_running"] = LaunchIfNeeded;
            if (WindowTimeout != baseline.WindowTimeout) patch["window_timeout_sec"] = WindowTimeout;
            if (SettleRounds != baseline.SettleRounds) patch["max_settle_rounds"] = SettleRounds;
            if (ForceAfterTimeout != baseline.ForceAfterTimeout) patch["force_after_timeout"] = ForceAfterTimeout;
            if (CloseTimeout != baseline.CloseTimeout) patch["graceful_timeout_sec"] = CloseTimeout;
            if (CloseOnFailure != baseline.CloseOnFailure) patch["close_on_failure"] = CloseOnFailure;
            if (TradeTimeout != baseline.TradeTimeout) patch["arrival_timeout_seconds"] = TradeTimeout;
            var hotkeys = new JsonObject();
            if (StartShortcut != baseline.StartShortcut) hotkeys["start"] = StartShortcut;
            if (StopShortcut != baseline.StopShortcut) hotkeys["stop"] = StopShortcut;
            if (hotkeys.Count > 0) patch["hotkeys"] = hotkeys;
            return patch;
        }
    }
}

public sealed class SettingsNumberBox : DockPanel
{
    private readonly TextBox _entry = new() { MinWidth = 40, MinHeight = 32, TabIndex = 0 };
    private readonly TextBlock _unit = new() { Margin = new Thickness(6, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center };

    public SettingsNumberBox()
    {
        var buttons = new StackPanel { Orientation = Orientation.Horizontal };
        var decrease = new RepeatButton { Content = "−", MinWidth = 28, MinHeight = 32, TabIndex = 1, ToolTip = "减少" };
        var increase = new RepeatButton { Content = "+", MinWidth = 28, MinHeight = 32, TabIndex = 2, ToolTip = "增加" };
        KeyboardNavigation.SetTabNavigation(this, KeyboardNavigationMode.Local);
        decrease.Click += (_, _) => Adjust(-1);
        increase.Click += (_, _) => Adjust(1);
        buttons.Children.Add(decrease);
        buttons.Children.Add(increase);
        SetDock(_unit, Dock.Right);
        SetDock(buttons, Dock.Right);
        Children.Add(_unit);
        Children.Add(buttons);
        Children.Add(_entry);
        _entry.TextChanged += (_, _) => Edited?.Invoke();
        _entry.PreviewKeyDown += (_, args) =>
        {
            if (args.Key is not (Key.Up or Key.Down))
                return;
            args.Handled = true;
            Adjust(args.Key == Key.Up ? 1 : -1);
        };
        Loaded += (_, _) =>
        {
            var label = AutomationProperties.GetName(this);
            AutomationProperties.SetName(_entry, label);
            AutomationProperties.SetHelpText(_entry, $"输入 {Minimum}–{Maximum} 的整数{(Unit.Length > 0 ? $"，单位为{Unit}" : "")}。");
            AutomationProperties.SetName(decrease, $"减少{label}");
            AutomationProperties.SetName(increase, $"增加{label}");
        };
    }

    public int Minimum { get; set; }
    public int Maximum { get; set; } = 100;
    public string Unit
    {
        get => _unit.Text;
        set => _unit.Text = value;
    }

    internal event Action? Edited;
    internal string ValueText => TryRead(out int value) ? value.ToString(CultureInfo.InvariantCulture) : _entry.Text.Trim();
    internal bool TryRead(out int value) =>
        int.TryParse(_entry.Text.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out value)
        && value >= Minimum && value <= Maximum;

    internal void SetText(string text)
    {
        if (ValueText != text)
            _entry.Text = text;
    }

    internal bool FocusEntry() => _entry.Focus();

    private void Adjust(int amount)
    {
        int adjusted = Math.Clamp(TryRead(out var value) ? value + amount : Minimum, Minimum, Maximum);
        SetText(adjusted.ToString(CultureInfo.InvariantCulture));
    }
}

public sealed class SettingsHotkeyBox : DockPanel
{
    private readonly Button _display = new() { MinHeight = 32, TabIndex = 0, HorizontalContentAlignment = HorizontalAlignment.Left };
    private readonly Button _clear = new() { Content = "清空", MinHeight = 32, TabIndex = 1, Margin = new Thickness(6, 0, 0, 0) };
    private string _candidate = "";
    private string _caption = "";

    public SettingsHotkeyBox()
    {
        SetDock(_clear, Dock.Right);
        Children.Add(_clear);
        Children.Add(_display);
        KeyboardNavigation.SetTabNavigation(this, KeyboardNavigationMode.Local);
        _display.ToolTip = "点击开始录制，按下组合后按 Enter 或再次点击确认。Esc 取消。";
        AutomationProperties.SetHelpText(_display, "激活后录制快捷键，按 Enter 确认，按 Esc 取消。");
        AutomationProperties.SetLiveSetting(_display, AutomationLiveSetting.Polite);
        _display.Click += (_, _) => Toggle();
        _display.LostKeyboardFocus += (_, _) => Cancel();
        _display.PreviewKeyDown += Record;
        _clear.Click += (_, _) => SetShortcut("");
        ShowText();
    }

    public string Caption
    {
        get => _caption;
        set
        {
            _caption = value;
            AutomationProperties.SetName(_clear, $"清空{value}");
            ShowText();
        }
    }

    internal string Shortcut { get; private set; } = "";
    internal bool IsRecording { get; private set; }
    internal event Action? Changed;
    internal event Action? RecordingChanged;

    internal bool FocusEntry() => _display.Focus();

    internal void SetShortcut(string value)
    {
        if (Shortcut == value)
            return;
        Cancel();
        Shortcut = value;
        ShowText();
        Changed?.Invoke();
    }

    internal void Cancel() => End(false);

    private void Toggle()
    {
        if (IsRecording)
        {
            End(true);
            return;
        }
        _display.Focus();
        IsRecording = true;
        _candidate = "";
        ShowText("请按下快捷键");
        RecordingChanged?.Invoke();
    }

    private void End(bool commit)
    {
        if (!IsRecording)
            return;
        var previous = Shortcut;
        if (commit && _candidate.Length != 0)
            Shortcut = _candidate;
        IsRecording = false;
        _candidate = "";
        ShowText();
        if (previous != Shortcut)
            Changed?.Invoke();
        RecordingChanged?.Invoke();
    }

    private void ShowText(string? recordingText = null, bool error = false)
    {
        var text = recordingText ?? (Shortcut.Length > 0 ? Shortcut : "设置快捷键");
        _display.Content = text;
        _clear.IsEnabled = !IsRecording && Shortcut.Length > 0;
        if (error)
            _display.SetResourceReference(Control.ForegroundProperty, "ErrorBrush");
        else
            _display.ClearValue(Control.ForegroundProperty);
        AutomationProperties.SetName(_display, $"{_caption}，{text}");
        if (_display.IsKeyboardFocused && AutomationPeer.ListenerExists(AutomationEvents.LiveRegionChanged))
            UIElementAutomationPeer.CreatePeerForElement(_display)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private void Record(object sender, KeyEventArgs e)
    {
        if (!IsRecording)
            return;
        e.Handled = true;
        var key = e.Key == Key.System ? e.SystemKey : e.Key;
        if (e.IsRepeat || key is Key.LeftCtrl or Key.RightCtrl or Key.LeftShift or Key.RightShift
            or Key.LeftAlt or Key.RightAlt or Key.LWin or Key.RWin or Key.None)
            return;
        if (key == Key.Escape)
        {
            Cancel();
            return;
        }
        if (key == Key.Enter && Keyboard.Modifiers == ModifierKeys.None && _candidate.Length > 0)
        {
            End(true);
            return;
        }
        try
        {
            _candidate = DesktopShortcut.FromKey(key, Keyboard.Modifiers).Text;
            ShowText(_candidate);
        }
        catch (ArgumentException error)
        {
            _candidate = "";
            ShowText(error.Message, error: true);
        }
    }
}
