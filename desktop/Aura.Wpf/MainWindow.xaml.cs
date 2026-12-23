using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Threading;

namespace Aura.Wpf;

public partial class MainWindow : Window
{
    private const string WindowTitle = "Aura 雷索纳斯控制台";
    private const double CompactNavigationThreshold = 1060;
    private const int HelpHotkeyId = 0x6002;
    private const int HotkeyMessage = 0x0312;
    private const uint HotkeyNoRepeat = 0x4000;
    private const uint VirtualKeyF1 = 0x70;
    private static readonly HashSet<string> ToolPages =
    [
        "trade_preview", "read_train_carriage_counts", "player_data_refresh", "team_recommendation", "affix_refresh", "calculation_recording",
        "consciousness_deep_dive", "witches", "bstower", "eternal_scuffle", "daily_rewards"
    ];

    private enum NavigationSource { Pane, Picker, Link, Back }

    private sealed record BackPage(string Page, Action? RestoreView, UIElement? Focus);

    public static readonly DependencyProperty IsCompactProperty = DependencyProperty.Register(
        nameof(IsCompact), typeof(bool), typeof(MainWindow), new PropertyMetadata(false));

    public bool IsCompact
    {
        get => (bool)GetValue(IsCompactProperty);
        private set => SetValue(IsCompactProperty, value);
    }

    private readonly DesktopSession _session;
    private readonly WorkflowView _workflow;
    private readonly ToolsView _tools;
    private readonly RunStatusModel _runStatus;
    private RuntimeStatusView? _runtime;
    private readonly HistoryView _history;
    private SettingsView? _settings;
    private (string Text, bool Error)? _hotkeyStatus;
    private SettingsView SettingsPage => _settings ??= CreateSettingsPage();
    private bool IsRecordingShortcut => _settings?.IsRecording == true;
    private TutorialView? _tutorial;
    private readonly DispatcherTimer _shutdownWatchdog;
    private readonly Stack<BackPage> _backPages = new();
    private NativeHotkeys? _hotkeys;
    private HwndSource? _windowSource;
    private WindowState _lastVisibleState;
    private bool _helpHotkeyRegistered;
    private bool _taskUsesF1;
    private bool _startUsesPickerShortcut;
    private bool _stopUsesPickerShortcut;
    private JsonObject? _failure;
    private string _failureText = "";
    private string _page = "";
    private long _navigationRevision;
    private long? _lastPageSelectionAt;
    private bool _startupComplete;
    private bool _statusNeedsAttention;
    private bool _refreshingTarget;
    private bool _stoppingFromHotkey;
    private bool _promptOpen;
    private bool _closing;
    private bool _closeReady;
    private bool _battleShutdownPending;
    private bool _forcing;

    public MainWindow(DesktopSession session)
    {
        _session = session;
        InitializeComponent();
        Width = Math.Min(Width, Math.Max(400, SystemParameters.WorkArea.Width - 24));
        Height = Math.Min(Height, Math.Max(400, SystemParameters.WorkArea.Height - 48));
        MinWidth = Math.Min(MinWidth, Width);
        MinHeight = Math.Min(MinHeight, Height);

        VersionLabel.Text = ShellVersion.Read(session.RootPath);
        SetTaskF1(false);
        _workflow = new WorkflowView(session);
        _tools = new ToolsView(session);
        _runStatus = new RunStatusModel(session, _workflow, _tools);
        _history = new HistoryView(session);
        _update = new DesktopUpdateCoordinator(session.RootPath, Dispatcher);
        _update.Changed += UpdateHelperChanged;
        _session.NavigationRequested += NavigateFromLink;
        _session.ErrorReported += ShowError;
        _session.Subscribe(Receive, "state", "target", "log", "progress", "result", "failure", "workflow_step");
        _runStatus.Changed += UpdateRunState;
        _workflow.CaptureStartNavigation = CaptureWorkflowStartNavigation;
        Deactivated += (_, _) => _navigationRevision++;
        _shutdownWatchdog = new DispatcherTimer();
        _shutdownWatchdog.Tick += ShutdownWatchdogTick;
        Navigate("workflow", NavigationSource.Pane);
    }

    private SettingsView CreateSettingsPage()
    {
        var page = new SettingsView(_session, _update) { BindHotkeys = ApplyHotkeys };
        page.RecordingChanged += SetRecording;
        page.RestartForUpdateRequested += RestartForUpdate;
        if (_hotkeyStatus is { } status)
            page.ShowHotkeyStatus(status.Text, status.Error);
        return page;
    }

    private void ShowHotkeyStatus(string text, bool error = false)
    {
        _hotkeyStatus = (text, error);
        _settings?.ShowHotkeyStatus(text, error);
    }

    private void ShellSizeChanged(object sender, SizeChangedEventArgs e)
    {
        if (e.WidthChanged)
            IsCompact = e.NewSize.Width < CompactNavigationThreshold;
    }

    private void WindowSourceInitialized(object? sender, EventArgs e)
    {
        if (PresentationSource.FromVisual(this) is HwndSource source)
        {
            _windowSource = source;
            _hotkeys = new NativeHotkeys(source);
            _hotkeys.Activated += HotkeyActivated;
            source.AddHook(HelpWindowMessage);
            UpdateHelpHotkey();
        }
        else
        {
            ShowHotkeyStatus("无法初始化全局快捷键监听。", true);
        }
    }

    private async void WindowLoaded(object sender, RoutedEventArgs e)
    {
        Loaded -= WindowLoaded;
        RevealPage(NavigationSource.Pane, growSelectionCue: false);
        try
        {
            await _session.StartAsync();
        }
        catch (Exception error)
        {
            if (!_closing)
            {
                _runStatus.ConnectionFailed();
                UpdateRunState();
                RefreshTargetButton.IsEnabled = false;
                SetTargetStatus("后端连接失败，请重启应用", "ErrorBrush", error.Message);
                ShowError("无法连接后端，请重新启动应用", error);
            }
            return;
        }

        if (_closing)
            return;
        _startupComplete = true;
        UpdateRunState();
        if (_session.LastState.ContainsKey("runtime_preparing"))
            DisplayPreparationStatus();
        else
            _ = RefreshTargetAsync();
        try
        {
            var values = await _session.ReadInitialConfigAsync("settings");
            var hotkeys = values["hotkeys"] as JsonObject
                ?? throw new DesktopProtocolException("后台未返回全局快捷键设置。");
            if (!_closing)
                ApplyHotkeys(ShellJson.Text(hotkeys, "start"), ShellJson.Text(hotkeys, "stop"));
        }
        catch (Exception error)
        {
            if (!_closing)
            {
                _session.MarkStartup("hotkeys_failed");
                ShowHotkeyStatus($"全局快捷键未生效：{error.Message}", true);
                ShowError("全局快捷键未生效", error);
            }
        }
        _session.MarkStartup("hotkeys_finished");
    }

    private void NavigateFromLink(string destination)
    {
        if (_closing)
            return;
        var animate = PointerNavigation;
        if (_page == "tools" && destination == "trade" &&
            _backPages.TryPeek(out var previous) && previous.Page == "workflow")
        {
            _backPages.Pop();
            Navigate(destination, NavigationSource.Back, animate);
            return;
        }
        Navigate(destination, NavigationSource.Link, animate);
    }

    private Func<bool>? CaptureWorkflowStartNavigation()
    {
        if (!CanFollowWorkflowStart())
            return null;

        // A delayed acceptance may only navigate from the page visit that submitted it.
        var revision = _navigationRevision;
        return () => revision == _navigationRevision && CanFollowWorkflowStart();
    }

    private bool CanFollowWorkflowStart() => _page == "workflow" && IsActive && !_closing && !_pickerOpen &&
        !_promptOpen && !IsRecordingShortcut && !ComponentDispatcher.IsThreadModal;

    private void Navigate(string destination, NavigationSource source, bool animate = false, BackPage? backPage = null)
    {
        var opensRoot = source is (NavigationSource.Pane or NavigationSource.Picker) &&
            destination is ("workflow" or "tools");
        if (_closing)
            return;
        if (NavFor(_page)?.SelectionCue is { } cue)
            SurfaceMotion.EndReveal(cue);
        if (destination == _page && !opensRoot)
            return;
        var page = destination switch
        {
            "trade" or "battle" or "workflow_details" => "workflow",
            "tool_details" => "tools",
            "game_settings" or "hotkey_settings" => "settings",
            _ when ToolPages.Contains(destination) => "tools",
            _ => destination
        };
        var content = page switch
        {
            "workflow" => (UserControl)_workflow, "runtime" => _runtime ??= new RuntimeStatusView(_runStatus, _session),
            "tools" => _tools, "history" => _history, "settings" => SettingsPage,
            "tutorial" => _tutorial ??= new TutorialView(_session), _ => null
        };
        if (content is null)
            return;
        var pageChanged = _page != page;
        if (opensRoot && !pageChanged)
        {
            if (IsCurrentPageDetail())
            {
                _navigationRevision++;
                SurfaceMotion.EndReveal(PageHost);
                OpenPageRoot(page, animate && !_pickerOpen,
                    restoreFocus: source == NavigationSource.Picker || content.IsKeyboardFocusWithin);
            }
            return;
        }
        if (destination == "tool_details" && !_tools.OpenShellOperation(animate && !pageChanged))
            return;

        _navigationRevision++;
        var growSelectionCue = false;
        if (pageChanged)
        {
            var selectedAt = Environment.TickCount64;
            growSelectionCue = _lastPageSelectionAt is not long previousSelectionAt ||
                selectedAt - previousSelectionAt >= SurfaceMotion.SelectionCueMilliseconds;
            _lastPageSelectionAt = selectedAt;
            var newPaneTrail = source == NavigationSource.Pane && page is not ("runtime" or "tutorial");
            if (newPaneTrail)
                _backPages.Clear();
            // Keep one way back to an open detail when starting a fresh sidebar trail.
            if (source != NavigationSource.Back && _page.Length > 0 && (!newPaneTrail || IsCurrentPageDetail()))
                _backPages.Push(CaptureBackPage());

            if (_page == "settings")
                _settings?.Deactivate();
            if (NavFor(_page) is { } previous)
                previous.IsChecked = false;

            if (opensRoot)
                OpenPageRoot(page, animate: false, restoreFocus: false);
            else
                backPage?.RestoreView?.Invoke();

            _page = page;
            PageHost.Content = content;
            PageTitle.Text = PageName(page);
            if (NavFor(page) is { } current)
                current.IsChecked = true;
            UpdateBackButton();
        }

        Func<bool>? focusDetail = null;
        if (destination is "trade" or "battle")
            _workflow.SelectTask(destination);
        else if (destination == "workflow_details")
        {
            _workflow.OpenShellRunDetails(animate && !pageChanged);
            focusDetail = _workflow.FocusShellDetail;
        }
        else if (destination == "tool_details")
            focusDetail = _tools.FocusReport;
        else if (ToolPages.Contains(destination))
            _tools.SelectTask(destination);
        else if (page == "settings")
            SettingsPage.Activate(destination switch { "game_settings" => 0, "hotkey_settings" => 1, _ => null });
        if (page == "history")
            _ = _history.RefreshAsync();
        if (animate && !_pickerOpen && (pageChanged || focusDetail is null))
            RevealPage(source, growSelectionCue);
        else
            SurfaceMotion.EndReveal(PageHost);
        if ((pageChanged && source != NavigationSource.Pane) || focusDetail is not null)
            FocusPageTitle(page, backPage: backPage, focusDetail: focusDetail);
    }

    private bool IsCurrentPageDetail() => _page switch
    {
        "workflow" => _workflow.IsShellDetailOpen,
        "tools" => _tools.IsShellDetailOpen,
        _ => false
    };

    private void OpenPageRoot(string page, bool animate, bool restoreFocus)
    {
        if (page == "workflow")
            _workflow.OpenShellRoot(animate, restoreFocus);
        else if (page == "tools")
            _tools.OpenShellRoot(animate, restoreFocus);
    }

    private BackPage CaptureBackPage()
    {
        Action? restore = _page switch
        {
            "workflow" => _workflow.CaptureShellView(),
            "tools" => _tools.CaptureShellView(),
            _ => null
        };
        var focus = PageHost.Content is UserControl { IsKeyboardFocusWithin: true }
            ? Keyboard.FocusedElement as UIElement : null;
        return new BackPage(_page, restore, focus);
    }

    private static bool PointerNavigation => InputManager.Current.MostRecentInputDevice is MouseDevice or TouchDevice or StylusDevice;

    private void RevealPage(NavigationSource source, bool growSelectionCue)
    {
        var backwards = source == NavigationSource.Back;
        SurfaceMotion.Reveal(PageHost, backwards);
        if (growSelectionCue && NavFor(_page)?.SelectionCue is { } cue)
            SurfaceMotion.GrowSelectionCue(cue);
    }

    private ShellNavigationButton? NavFor(string page) => page switch
    {
        "workflow" => WorkflowNav,
        "runtime" => RuntimeNav,
        "tools" => ToolsNav,
        "history" => HistoryNav,
        "settings" => SettingsNav,
        "tutorial" => HelpButton,
        _ => null
    };

    private string PageName(string page) => NavFor(page)?.Content as string ?? "";

    private void SelectPage(object? sender, EventArgs e)
    {
        if (sender is ShellNavigationButton { Tag: string page })
            Navigate(page, NavigationSource.Pane, PointerNavigation);
    }

    private void OpenRuntimeStatus(object sender, RoutedEventArgs e) => NavigateFromLink("runtime");

    private void UpdateBackButton()
    {
        BackButton.Visibility = _backPages.TryPeek(out var previous) ? Visibility.Visible : Visibility.Collapsed;
        if (previous is null)
            return;
        var label = $"返回{PageName(previous.Page)}";
        BackButton.ToolTip = $"{label}（Alt+←）";
        AutomationProperties.SetName(BackButton, label);
    }

    private void GoBackClicked(object sender, RoutedEventArgs e) => GoBack(PointerNavigation);

    private bool GoBack(bool animate = false)
    {
        if (_closing || _pickerOpen || !_backPages.TryPop(out var previous))
            return false;
        Navigate(previous.Page, NavigationSource.Back, animate, previous);
        return true;
    }

    private void FocusPageTitle(string page, bool onlyIfFocusLost = false, BackPage? backPage = null,
        Func<bool>? focusDetail = null)
    {
        var revision = _navigationRevision;
        Dispatcher.BeginInvoke(DispatcherPriority.Input, new Action(() =>
        {
            if (revision == _navigationRevision && _page == page && IsActive && !_closing && !_pickerOpen &&
                (!onlyIfFocusLost || !ShellContent.IsKeyboardFocusWithin) && !RestoreBackFocus(backPage) &&
                focusDetail?.Invoke() != true)
                PageTitle.Focus();
        }));
    }

    private bool RestoreBackFocus(BackPage? backPage)
    {
        if (backPage is null)
            return false;
        if (backPage.Focus is { IsVisible: true, IsEnabled: true } focus &&
            PageHost.Content is UserControl content && focus.IsDescendantOf(content) && focus.Focus())
            return true;

        return backPage.Page switch
        {
            "workflow" => _workflow.FocusShellDetail(),
            "tools" => _tools.FocusShellDetail(),
            _ => false
        };
    }

    private void WindowKeyDown(object sender, KeyEventArgs e)
    {
        if (IsRecordingShortcut || _closing)
            return;
        var key = e.Key == Key.System ? e.SystemKey : e.Key;
        if (HandlePickerKey(e, key))
            return;
        if (key == Key.F1 && Keyboard.Modifiers == ModifierKeys.None && !_taskUsesF1)
        {
            e.Handled = true;
            if (!e.IsRepeat)
                ShowTutorialFromShortcut();
        }
        else if (key == Key.BrowserBack || (key == Key.Left && Keyboard.Modifiers == ModifierKeys.Alt))
            e.Handled = GoBack();
    }

    private void WindowStateChanged(object? sender, EventArgs e)
    {
        if (WindowState != WindowState.Minimized)
            _lastVisibleState = WindowState;
        UpdateHelpHotkey();
    }

    private void ShowTutorialFromShortcut()
    {
        if (_closing || _pickerOpen || IsRecordingShortcut || _promptOpen || ComponentDispatcher.IsThreadModal)
            return;
        if (WindowState == WindowState.Minimized)
        {
            WindowState = _lastVisibleState;
            Activate();
        }
        if (_page == "tutorial")
            FocusPageTitle("tutorial");
        else
            Navigate("tutorial", NavigationSource.Link);
    }

    private void UpdateHelpHotkey()
    {
        // Reserve F1 only while minimized, and give configured task shortcuts priority.
        if (_closing || WindowState != WindowState.Minimized || IsRecordingShortcut || _taskUsesF1)
            ReleaseHelpHotkey();
        else if (!_helpHotkeyRegistered && _windowSource is { } source)
            _helpHotkeyRegistered = RegisterHotKey(source.Handle, HelpHotkeyId, HotkeyNoRepeat, VirtualKeyF1);
    }

    private void ReleaseHelpHotkey()
    {
        if (_helpHotkeyRegistered && _windowSource is { } source)
        {
            UnregisterHotKey(source.Handle, HelpHotkeyId);
            _helpHotkeyRegistered = false;
        }
    }

    private IntPtr HelpWindowMessage(IntPtr hwnd, int message, IntPtr wParam, IntPtr lParam, ref bool handled)
    {
        if (message == HotkeyMessage && wParam.ToInt32() == HelpHotkeyId)
        {
            handled = true;
            if (_helpHotkeyRegistered)
                ShowTutorialFromShortcut();
        }
        return IntPtr.Zero;
    }

    private void SetTaskF1(bool value)
    {
        _taskUsesF1 = value;
        var caption = value ? "跑商教程" : "跑商教程（F1）";
        var version = VersionLabel.Text;
        HelpButton.ToolTip = version.Length > 0 ? $"{caption}\n版本 {version}" : caption;
        AutomationProperties.SetAcceleratorKey(HelpButton, value ? "" : "F1");
    }

    private Action ApplyHotkeys(string start, string stop)
    {
        if (_hotkeys is null)
            throw new InvalidOperationException("无法初始化全局快捷键监听。");
        var startText = DesktopShortcut.Parse(start).Text;
        var stopText = DesktopShortcut.Parse(stop).Text;
        var taskUsesF1 = startText == "F1" || stopText == "F1";
        var previouslyUsedF1 = _taskUsesF1;
        var previousPickerShortcuts = (_startUsesPickerShortcut, _stopUsesPickerShortcut);
        ReleaseHelpHotkey();
        Action undo;
        try
        {
            undo = _hotkeys.Configure(start, stop);
            SetTaskF1(taskUsesF1);
            (_startUsesPickerShortcut, _stopUsesPickerShortcut) = (startText == "Ctrl+K", stopText == "Ctrl+K");
        }
        finally
        {
            UpdateHelpHotkey();
        }
        ShowHotkeyStatus(_hotkeys.Status);
        return () =>
        {
            if (_closing)
                return;
            ReleaseHelpHotkey();
            try
            {
                undo();
                SetTaskF1(previouslyUsedF1);
                (_startUsesPickerShortcut, _stopUsesPickerShortcut) = previousPickerShortcuts;
            }
            finally
            {
                UpdateHelpHotkey();
            }
            ShowHotkeyStatus(_hotkeys.Status);
        };
    }

    private void SetRecording(bool recording)
    {
        if (_closing || _hotkeys is null)
            return;
        ReleaseHelpHotkey();
        try
        {
            _hotkeys.Suspend(recording);
            if (!recording)
                ShowHotkeyStatus(_hotkeys.Status);
        }
        catch (Exception error)
        {
            ShowHotkeyStatus($"全局快捷键未生效：{error.Message}", true);
            ShowError("快捷键配置失败", error);
        }
        finally
        {
            UpdateHelpHotkey();
        }
    }

    private async void HotkeyActivated(bool start)
    {
        if (!_startupComplete || _closing || IsRecordingShortcut)
            return;
        var state = _session.LastState;
        var workflowActive = ShellJson.Flag(state, "workflow_active");
        var active = ShellJson.Flag(state, "busy") || workflowActive;
        // A registered chord arrives here instead of PreviewKeyDown. An active stop keeps priority.
        if (IsActive && (start ? _startUsesPickerShortcut : _stopUsesPickerShortcut && !active))
        {
            OpenPicker();
            return;
        }
        if (start)
        {
            if (!active && !_pickerOpen && !_promptOpen && !ComponentDispatcher.IsThreadModal)
            {
                try
                {
                    _workflow.StartFromHotkey();
                }
                catch (Exception error)
                {
                    ShowError("启动流程失败", error);
                }
            }
            return;
        }

        if (!active || ShellJson.Flag(state, "stopping") || _stoppingFromHotkey)
            return;
        _stoppingFromHotkey = true;
        try
        {
            if (workflowActive)
                await _workflow.StopWorkflow();
            else
                await _session.CallAsync("cancel");
        }
        catch (Exception error)
        {
            ShowError("发送停止请求失败", error);
        }
        finally
        {
            _stoppingFromHotkey = false;
        }
    }

    private async void RefreshTargetClicked(object sender, RoutedEventArgs e) => await RefreshTargetAsync();

    private async Task RefreshTargetAsync()
    {
        if (_refreshingTarget || _closing || ShellJson.Flag(_session.LastState, "runtime_preparing"))
            return;
        _refreshingTarget = true;
        RefreshTargetButton.IsEnabled = false;
        SetTargetStatus("正在检测游戏窗口", "CaptionBrush");
        try
        {
            if (ShellJson.Text(_session.LastState, "runtime_error").Length > 0)
            {
                await _session.CallAsync("get_state", new { retry_startup = true });
                return;
            }
            var target = await _session.CallAsync("target");
            if (!_closing)
                DisplayTarget(target);
        }
        catch (Exception error)
        {
            if (!_closing)
            {
                SetTargetStatus("窗口检测失败", "ErrorBrush", error.Message);
                ShowError("刷新目标失败", error);
            }
        }
        finally
        {
            _refreshingTarget = false;
            if (!_closing)
                RefreshTargetButton.IsEnabled = !ShellJson.Flag(_session.LastState, "runtime_preparing");
        }
    }

    private void DisplayPreparationStatus()
    {
        var state = _session.LastState;
        var preparing = ShellJson.Flag(state, "runtime_preparing");
        RefreshTargetButton.IsEnabled = !preparing && !_refreshingTarget;
        if (preparing)
            SetTargetStatus("正在准备执行端", "CaptionBrush");
        else if (ShellJson.Text(state, "runtime_error") is { Length: > 0 } error)
            SetTargetStatus("初始化失败，点击刷新目标重试", "ErrorBrush", error);
    }

    private void DisplayTarget(JsonObject data)
    {
        var target = data["target"] as JsonObject;
        var ready = ShellJson.Flag(data, "ok") && target is not null && ShellJson.Flag(target, "visible", true);
        var title = ShellJson.Text(target, "title");
        var error = ShellJson.Text(data, "error");
        var executable = ShellJson.Text(data, "target_executable_path");
        if (ready)
            SetTargetStatus(title.Length > 0 ? $"已连接：{title}" : "已连接窗口", "SuccessBrush", executable);
        else if (executable.Length > 0)
            SetTargetStatus("等待指定游戏", "WarningBrush", error.Length > 0 ? $"{executable}\n{error}" : executable);
        else if (error.Length > 0)
            SetTargetStatus($"窗口检测失败：{FirstLine(error)}", "ErrorBrush", error);
        else
            SetTargetStatus("未连接窗口", "WarningBrush", "请确认游戏已打开，且窗口可见。");
    }

    private void SetTargetStatus(string message, string brush, string detail = "")
    {
        TargetLabel.ToolTip = ShellJson.First(detail, message);
        AutomationProperties.SetHelpText(TargetLabel, detail);
        TargetLabel.SetResourceReference(TextBlock.ForegroundProperty, brush);
        SetLiveText(TargetLabel, message);
    }

    private void UpdateRunState()
    {
        if (_closing)
            return;
        var runtimeState = _runStatus.Current.State;
        if (runtimeState == "disconnected")
        {
            SetRunState(_startupComplete ? "执行端已断开" : "执行端未连接", "ErrorBrush");
            return;
        }
        if (!_startupComplete)
            return;

        var state = _session.LastState;
        if (ShellJson.Flag(state, "runtime_preparing"))
            SetRunState("准备中", "AccentBrush");
        else if (ShellJson.Text(state, "runtime_error").Length > 0)
            SetRunState("初始化失败", "ErrorBrush");
        else if (runtimeState == "stopping" || ShellJson.Flag(state, "stopping"))
            SetRunState("正在停止", "WarningBrush");
        else if (runtimeState == "waiting_confirmation")
            SetRunState("等待确认", "WarningBrush");
        else if (runtimeState == "starting")
            SetRunState("正在启动任务", "AccentBrush");
        else if (runtimeState == "running" || ShellJson.Flag(state, "busy") || ShellJson.Flag(state, "workflow_active"))
            SetRunState("任务运行中", "AccentBrush");
        else
            SetRunState("空闲", "CaptionBrush");
    }

    private void SetRunState(string message, string brush)
    {
        if (RunStateLabel.Text == message)
            return;
        RunStateLabel.SetResourceReference(TextBlock.ForegroundProperty, brush);
        SetLiveText(RunStateLabel, message);
        AutomationProperties.SetHelpText(RuntimeStatusButton, message);
    }

    private void Receive(JsonObject message)
    {
        if (message["data"] is not JsonObject data)
            return;
        var type = ShellJson.Text(message, "event");
        if (_closing)
        {
            if (!_forcing && IsBattleActive(_session.LastState))
                _battleShutdownPending = true;
            var closeError = ShellJson.Text(data, "shutdown_error");
            if (type == "failure" && ShellJson.Text(data, "stage") == "shutdown")
                closeError = HistoryView.FailureText(data);
            if (closeError.Length > 0)
                SetStatus($"后台退出未完成：{closeError}", "ErrorBrush");
            return;
        }

        switch (type)
        {
            case "state":
                if (_startupComplete)
                    UpdateRunState();
                if (!_startupComplete && data["tasks"] is JsonArray { Count: > 0 } tasks)
                    SetStatus($"已加载 {tasks.Count} 个 PC 任务");
                if (data["target"] is JsonObject target)
                    DisplayTarget(target);
                if (data.ContainsKey("runtime_preparing"))
                    DisplayPreparationStatus();
                break;
            case "target":
                DisplayTarget(data);
                break;
            case "log":
                var messageText = ShellJson.Text(data, "message");
                if (messageText.Length > 0 && _failure is null && !_statusNeedsAttention)
                    SetStatus(messageText, announce: false);
                break;
            case "progress" when ShellJson.Text(data, "phase") == "started":
                ShowFailure("", null);
                var item = data["item"] as JsonObject;
                var label = ShellJson.First(ShellJson.Text(data, "label"), ShellJson.Text(item, "label"), "任务");
                SetStatus($"正在派发：{label}");
                break;
            case "progress" when ShellJson.Text(data, "phase") == "poll_error":
                SetStatus(ShellJson.First(HistoryView.FailureText(data), "暂时无法读取任务状态。"), "WarningBrush");
                break;
            case "result":
                var resultFailure = HistoryView.FailureText(data);
                if (IsCancelledResult(data))
                    SetStatus("任务已停止", "WarningBrush");
                else if (resultFailure.Length > 0)
                    SetStatus($"任务失败：{resultFailure}", "ErrorBrush");
                else
                    SetStatus("任务已结束");
                if (resultFailure.Length > 0 && !ShellJson.Flag(_session.LastState, "workflow_active"))
                    ShowFailure(resultFailure, data);
                break;
            case "failure":
                var failure = ShellJson.First(HistoryView.FailureText(data), "执行中断。");
                SetStatus($"执行端错误：{failure}", "ErrorBrush");
                if (!ShellJson.Flag(_session.LastState, "workflow_active") &&
                    !(ShellJson.Text(data, "stage") == "poll_run" && ShellJson.Flag(data, "recoverable")))
                {
                    ShowFailure(failure, data);
                }
                break;
            case "workflow_step" when string.IsNullOrEmpty(ShellJson.Text(data, "step")) ||
                                      ShellJson.Text(data, "step") == "workflow":
                var detail = ShellJson.Text(data, "detail");
                if (detail.Length > 0)
                {
                    var status = ShellJson.Text(data, "state");
                    if (status == "failed")
                        SetStatus($"流程失败：{detail}", "ErrorBrush");
                    else
                        SetStatus(detail, status is "cancelled" or "stopping" ? "WarningBrush" : "CaptionBrush");
                }
                break;
        }
    }

    private void SetStatus(string message, string brush = "CaptionBrush", bool announce = true)
    {
        _statusNeedsAttention = brush is "ErrorBrush" or "WarningBrush";
        StatusLabel.ToolTip = message;
        StatusLabel.SetResourceReference(TextBlock.ForegroundProperty, brush);
        SetLiveText(StatusLabel, FirstLine(message), announce);
    }

    private static void SetLiveText(TextBlock label, string message, bool announce = true)
    {
        if (label.Text == message)
            return;
        label.Text = message;
        if (announce && AutomationPeer.ListenerExists(AutomationEvents.LiveRegionChanged))
            UIElementAutomationPeer.CreatePeerForElement(label)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private static string FirstLine(string message) =>
        message.Split(['\r', '\n'], StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? message;

    private static bool IsCancelledResult(JsonObject data)
    {
        if (ShellJson.Flag(data, "gui_timeout_cancelled"))
            return false;
        var summary = (data["run"] as JsonObject)?["summary"] as JsonObject ?? data["summary"] as JsonObject;
        return string.Equals(ShellJson.First(ShellJson.Text(data, "status"), ShellJson.Text(summary, "status"),
            ShellJson.Text(data["business"] as JsonObject, "status")), "cancelled", StringComparison.OrdinalIgnoreCase);
    }

    private void ShowError(string operation, Exception error)
    {
        if (_closing)
            return;
        if (operation == "后端连接中断")
            SetRunState("执行端已断开", "ErrorBrush");
        var headline = $"{operation}：{FirstLine(error.Message)}";
        SetStatus(headline, "ErrorBrush");
        ShowFailure(headline, new JsonObject { ["operation"] = operation, ["error"] = error.ToString() });
    }

    private void ShowFailure(string message, JsonObject? payload)
    {
        _failureText = message;
        _failure = payload;
        FailureButton.Visibility = payload is null ? Visibility.Collapsed : Visibility.Visible;
    }

    private void OpenFailure(object sender, RoutedEventArgs e)
    {
        if (_failure is not null)
            HistoryDiagnostics.Show(this, _session, _failureText, _failure);
    }

    private void WindowClosing(object? sender, CancelEventArgs e)
    {
        if (_updateClosePending)
        {
            if (!_updateFinalClose || !_update.CanApply || !CleanUpdateHostExit)
                e.Cancel = true;
            return;
        }
        if (_closeReady)
            return;
        e.Cancel = true;
        if (_promptOpen)
            return;
        ClosePicker();
        if (_closing)
        {
            if (_battleShutdownPending && !_forcing && Confirm("作战仍在停止中",
                "尚未确认游戏原生自动已关闭。继续等待可让执行端完成收尾；强制退出可能让游戏继续自动作战。",
                "继续等待", "强制退出"))
            {
                Trace.TraceWarning("[NativeBattleStop] user_forced_exit=true native_stopped=unconfirmed");
                _ = ForceShutdownAsync();
            }
            return;
        }

        var state = _session.LastState;
        if ((ShellJson.Flag(state, "busy") || ShellJson.Flag(state, "workflow_active")) &&
            !Confirm("任务仍在运行", "PC 自动化任务仍在运行。", "继续运行界面", "取消任务并退出"))
            return;

        _update.OwnerClosing();
        _battleShutdownPending = IsBattleActive(_session.LastState);
        _closing = true;
        _settings?.Deactivate();
        ReleaseHelpHotkey();
        _hotkeys?.Dispose();
        NavigationPane.IsEnabled = false;
        Header.IsEnabled = false;
        PageHost.IsEnabled = false;
        RuntimeStatusButton.IsEnabled = false;
        FailureButton.IsEnabled = false;
        Title = $"{WindowTitle} — 正在退出";
        SetRunState("正在退出", "WarningBrush");
        SetStatus(_battleShutdownPending ? "正在关闭游戏内自动作战。再次关闭窗口可选择强制退出。"
            : "正在停止后台任务并释放资源…");
        StartWatchdog(TimeSpan.FromSeconds(15));
        _ = ObserveShutdownRequestAsync(force: false);
        _ = ObserveExitAsync();
    }

    private static bool IsBattleActive(JsonObject state) =>
        ShellJson.Text(state, "active_kind") == "battle_run" || ShellJson.Text(state, "step") == "battle" ||
        ShellJson.Text(state, "task_ref").EndsWith(":auto_battle_dispatch_pc", StringComparison.OrdinalIgnoreCase);

    private async Task ObserveShutdownRequestAsync(bool force)
    {
        try
        {
            await _session.RequestShutdownAsync(force);
        }
        catch (Exception error)
        {
            if (!_session.HasExited && !_closeReady)
                SetStatus($"后台退出未完成：{error.Message}", "ErrorBrush");
        }
    }

    private async Task ObserveExitAsync()
    {
        try
        {
            await _session.WaitForExitAsync();
            if (_forcing)
                return;
            if (_battleShutdownPending && _session.ExitCode is not 0)
            {
                SetStatus("后台意外退出，原生自动停止未确认。请在游戏内手动检查。", "ErrorBrush");
                return;
            }
            CompleteClose();
        }
        catch (Exception error)
        {
            SetStatus($"等待后台退出失败：{error.Message}", "ErrorBrush");
        }
    }

    private void StartWatchdog(TimeSpan interval)
    {
        _shutdownWatchdog.Stop();
        _shutdownWatchdog.Interval = interval;
        _shutdownWatchdog.Start();
    }

    private async void ShutdownWatchdogTick(object? sender, EventArgs e)
    {
        if (_battleShutdownPending)
        {
            SetStatus("仍在等待游戏内自动作战停止。再次关闭窗口可选择强制退出。", "WarningBrush");
            StartWatchdog(TimeSpan.FromSeconds(60));
            return;
        }
        await ForceShutdownAsync();
    }

    private async Task ForceShutdownAsync()
    {
        if (_forcing || _closeReady)
            return;
        _forcing = true;
        _shutdownWatchdog.Stop();
        var wasBattle = _battleShutdownPending;
        SetStatus(wasBattle ? "正在强制退出。请在游戏内检查自动作战是否已停止。"
            : "后台退出超时，正在回收本次运行的工作进程…", "WarningBrush");
        try
        {
            _ = ObserveShutdownRequestAsync(force: true);
            var exit = _session.WaitForExitAsync();
            if (await Task.WhenAny(exit, Task.Delay(TimeSpan.FromSeconds(15))) != exit)
                await _session.ReclaimHostAsync();
            await exit;
            CompleteClose();
        }
        catch (Exception error)
        {
            SetStatus($"工作进程回收失败：{error.Message}", "ErrorBrush");
            StartWatchdog(TimeSpan.FromSeconds(5));
        }
        finally
        {
            _forcing = false;
        }
    }

    private void CompleteClose()
    {
        if (_closeReady)
            return;
        _shutdownWatchdog.Stop();
        _closeReady = true;
        if (!_promptOpen)
            Dispatcher.BeginInvoke(new Action(Close));
    }

    private void WindowClosed(object? sender, EventArgs e)
    {
        _updateOwnerClosed = true;
        bool installRequested = _updateClosePending && _updateFinalClose;
        var approval = installRequested && CleanUpdateHostExit ? _update.RequestApplyOnOwnerClosed() : null;
        _update.OwnerClosing();
        _shutdownWatchdog.Stop();
        _runStatus.Changed -= UpdateRunState;
        ReleaseHelpHotkey();
        _windowSource?.RemoveHook(HelpWindowMessage);
        _hotkeys?.Dispose();
        _session.Finish();
        if (installRequested)
            _ = FinishUpdateShutdownAsync(approval);
    }

    private bool Confirm(string title, string message, string stay, string proceed)
    {
        var dialog = new Window
        {
            Title = title, Owner = this, ShowInTaskbar = false, ResizeMode = ResizeMode.NoResize,
            SizeToContent = SizeToContent.Height, Width = 440, WindowStartupLocation = WindowStartupLocation.CenterOwner
        };
        var layout = new StackPanel { Margin = new Thickness(16) };
        layout.Children.Add(new TextBlock { Text = message, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 0, 0, 14) });
        var actions = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
        var safe = new Button { Content = stay, IsCancel = true, IsDefault = true, Margin = new Thickness(0, 0, 7, 0) };
        var confirm = new Button { Content = proceed };
        confirm.Click += (_, _) => dialog.DialogResult = true;
        actions.Children.Add(safe);
        actions.Children.Add(confirm);
        layout.Children.Add(actions);
        dialog.Content = layout;
        dialog.Loaded += (_, _) => safe.Focus();
        _promptOpen = true;
        try
        {
            return dialog.ShowDialog() == true;
        }
        finally
        {
            _promptOpen = false;
            if (_closeReady)
                Dispatcher.BeginInvoke(new Action(Close));
        }
    }

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool RegisterHotKey(IntPtr hwnd, int id, uint modifiers, uint virtualKey);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UnregisterHotKey(IntPtr hwnd, int id);
}

public sealed class ShellNavigationButton : ToggleButton
{
    public static readonly DependencyProperty GlyphProperty = DependencyProperty.Register(
        nameof(Glyph), typeof(string), typeof(ShellNavigationButton), new PropertyMetadata(""));

    public string Glyph
    {
        get => (string)GetValue(GlyphProperty);
        set => SetValue(GlyphProperty, value);
    }

    public event EventHandler? NavigationRequested;

    internal FrameworkElement? SelectionCue => Template?.FindName("Indicator", this) as FrameworkElement;

    // Keep selection navigation-driven for mouse, keyboard, and UI Automation.
    protected override void OnToggle() => NavigationRequested?.Invoke(this, EventArgs.Empty);
}

public sealed class DecorativeNavigationGlyph : TextBlock
{
    protected override AutomationPeer? OnCreateAutomationPeer() => null;
}
