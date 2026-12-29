using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class WorkflowView : UserControl
{
    private sealed class TaskDrag { }
    private readonly DesktopSession session;
    private readonly FreightEditor freight;
    private readonly BattleEditor battle;
    private readonly Dictionary<string, RailItem> rail = new();
    private readonly Dictionary<string, UIElement> editors = new();
    private readonly List<string> order = new();
    private readonly TextBlock gamePathLabel = Label();
    private readonly CheckBox autoLaunch = Check("自动启动游戏");
    private readonly TextBox windowTimeout = Field("90");
    private readonly TextBox settleRounds = Field("300");
    private readonly TextBox gracefulTimeout = Field("10");
    private readonly CheckBox forceClose = Check("超时后结束进程");
    private readonly (string Id, string Summary, CheckBox Check)[] rewardOptions =
    [
        ("daily_mission", "每日奖励", Check("每日奖励领取")),
        ("battle_pass", "通行证奖励", Check("通行证奖励领取")),
        ("commission_dispatch", "委托派遣", Check("委托派遣"))
    ];
    private readonly System.Threading.SemaphoreSlim workflowSaves = new(1, 1);
    private readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromSeconds(1) };
    private readonly Dictionary<string, string> parameterErrors = new();
    private JsonObject game = new();
    private JsonObject savedRewards = new();
    private string[]? savedTaskOrder;
    private HashSet<string>? savedEnabledSteps;
    private string selected = "startup";
    private bool loadedConfig;
    private bool loadingConfig;
    private bool applyingWorkflowConfig;
    private bool selectionRequested;
    private bool submitting;
    private bool savingParameters;
    private bool savingGame;
    private bool hostBusy;
    private bool workflowActive;
    private bool stopping;
    private bool cancelling;
    private bool shuttingDown;
    private bool closeOnFailure;
    private bool hasRun;
    private string gamePath = "";
    private string freightError = "";
    private string configError = "";
    private string orderSaveError = "";
    private string retryingParameters = "";
    private int pendingOrderSaves;
    private const string TradeRef = "tasks:auto_cycle_trade_pc.yaml:auto_cycle_trade_pc";
    private const string BattleRef = "tasks:auto_battle_dispatch_pc.yaml:auto_battle_dispatch_pc";
    private static readonly Dictionary<string, string> Titles = new()
    {
        ["startup"] = "进入主界面", ["trade"] = "货运", ["battle"] = "自动战斗",
        ["rewards"] = "奖励领取", ["prison_management"] = "整顿中心自动经营", ["close"] = "关闭游戏"
    };

    internal Func<Func<bool>?>? CaptureStartNavigation { get; set; }
    internal bool HasUpdateBlockingRun => hostBusy || workflowActive || submitting || stopping || cancelling;
    internal bool HasUpdateBlockingDraft => savingParameters || savingGame || freight.IsSaving || battle.IsSaving ||
        pendingOrderSaves > 0 || orderSaveError.Length > 0 || loadedConfig && Titles.Keys.Any(ParametersDirty);

    public WorkflowView(DesktopSession session)
    {
        this.session = session;
        InitializeComponent();
        freight = new FreightEditor(session);
        battle = new BattleEditor(session);

        foreach (var (key, title) in Titles) AddRailItem(key, title);
        order.AddRange(Titles.Keys);
        RebuildRail();
        editors["startup"] = BuildStartup();
        editors["trade"] = freight;
        editors["battle"] = battle;
        editors["rewards"] = BuildRewards();
        editors["prison_management"] = BuildPrisonManagement();
        editors["close"] = BuildClose();
        foreach (var editor in editors.Values)
        {
            Visible(editor, false);
            EditorHost.Children.Add(editor);
        }
        BindLifecycleSettings();
        PreviewMouseDown += (_, _) => pointerNavigation = true;
        PreviewKeyDown += (_, _) => pointerNavigation = false;
        TaskProgress.IsVisibleChanged += (_, e) =>
        {
            if (workflowActive && (bool)e.NewValue) SurfaceMotion.Progress(TaskProgress, TaskProgress.Value);
        };
        SyncControls();
        freight.Changed += RefreshFreightError;
        battle.Changed += SyncControls;
        Loaded += async (_, _) =>
        {
            OnContrastChanged(null, new(nameof(SystemParameters.HighContrast)));
            SystemParameters.StaticPropertyChanged += OnContrastChanged;
            timer.Start();
            if (!loadedConfig) await Initialize();
        };
        Unloaded += (_, _) =>
        {
            timer.Stop();
            SystemParameters.StaticPropertyChanged -= OnContrastChanged;
        };
        timer.Tick += (_, _) =>
        {
            UpdateElapsed();
            if (DateTime.UtcNow.Second < 2)
            {
                battle.RefreshSummary();
                RefreshStepSummaries();
            }
        };
        session.Subscribe(Receive, "state", "workflow_step", "progress", "result", "failure", "log");
        session.ConfigSaved += ConfigSaved;
    }

    public void SelectTask(string id)
    {
        if (Titles.ContainsKey(id)) OpenStep(id, animate: false, focus: false);
    }

    public async void StartFromHotkey()
    {
        if (!loadedConfig) await Initialize();
        await StartWorkflow(animate: false);
    }

    private async Task Initialize()
    {
        if (loadingConfig || loadedConfig) return;
        loadingConfig = true;
        configError = "";
        SyncControls();
        try
        {
            var workflow = await session.ReadInitialConfigAsync("workflow");
            game = await session.ReadInitialConfigAsync("game");
            ApplyWorkflowConfig(workflow);
            ApplyGameConfig();
            if (!session.LastState.ContainsKey("busy") ||
                !session.LastState.ContainsKey("runtime_preparing") && Text(session.LastState["tasks_error"]).Length > 0)
                await session.CallAsync("get_state");
            loadedConfig = true;
            SyncControls();
            session.MarkStartup("workflow_config");
            await Task.WhenAll(LoadTaskParameters("trade"), LoadTaskParameters("battle"));
        }
        catch (Exception ex)
        {
            session.MarkStartup("workflow_failed");
            configError = ex.Message;
            Error(this, "工作流程设置未加载", ex);
        }
        finally
        {
            loadingConfig = false;
            SyncControls();
            if (loadedConfig) session.MarkStartup("workflow_editable");
            session.MarkStartup("editors_finished");
        }
    }

    private async void RetryConfiguration(object sender, RoutedEventArgs e) => await Initialize();

    private async void RetryTaskParameters(object sender, RoutedEventArgs e)
    {
        if (retryingParameters.Length > 0) return;
        retryingParameters = selected;
        SyncControls();
        try { await LoadTaskParameters(retryingParameters); }
        finally
        {
            retryingParameters = "";
            SyncControls();
        }
    }

    private async Task LoadTaskParameters(string id)
    {
        try
        {
            if (id == "trade")
            {
                await freight.LoadAsync();
                RefreshFreightError();
            }
            else
            {
                await battle.LoadAsync();
                Notice("", "battle");
                SyncControls();
            }
            if (loadingConfig) session.MarkStartup(id == "trade" ? "freight_ready" : "battle_ready");
        }
        catch (Exception ex)
        {
            if (loadingConfig) session.MarkStartup(id == "trade" ? "freight_failed" : "battle_failed");
            if (id == "trade") freightError = ex.Message;
            else Notice(ex.Message, "battle");
            SyncControls();
        }
    }

    private void ApplyWorkflowConfig(JsonObject config)
    {
        var savedOrder = config.ContainsKey("task_order") ? Keys(config["task_order"]) : Titles.Keys;
        order.Clear();
        order.AddRange(savedOrder.Where(Titles.ContainsKey).Distinct());
        foreach (var key in Titles.Keys.Where(k => !order.Contains(k)))
            order.Insert((key is "rewards" or "prison_management") && order.Contains("close") ? order.IndexOf("close") : order.Count, key);
        if (!selectionRequested) selected = order[0];
        var enabled = config.ContainsKey("enabled") ? Keys(config["enabled"]).ToHashSet() :
            new[] { "startup", "trade", "battle", "close" }.ToHashSet();
        // A legacy "enabled" list may only have authorized collection.
        if (config["auto_prison_enabled"] is not JsonValue consent ||
            !consent.TryGetValue<bool>(out var approved) || !approved)
            enabled.Remove("prison_management");
        savedTaskOrder = order.ToArray();
        savedEnabledSteps = order.Where(enabled.Contains).ToHashSet();
        applyingWorkflowConfig = true;
        try
        {
            foreach (var item in rail.Values) item.Check.IsChecked = enabled.Contains(item.Id);
        }
        finally { applyingWorkflowConfig = false; }
        var components = config["reward_components"];
        var enabledRewards = components is JsonObject ? null : Keys(components).ToHashSet();
        foreach (var (id, _, check) in rewardOptions)
            check.IsChecked = components is JsonObject flags ? Flag(flags[id], id == "commission_dispatch") :
                !config.ContainsKey("reward_components") || enabledRewards?.Contains(id) == true;
        savedRewards = Rewards();
        closeOnFailure = Flag(config["close_on_failure"]);
        RebuildRail();
    }

    private void ApplyGameConfig()
    {
        gamePath = Text(game["executable_path"]);
        gamePathLabel.Text = ShellJson.First(Text(game["target_executable_path"]), gamePath, "未设置游戏路径");
        autoLaunch.IsChecked = Flag(game["launch_if_not_running"], true);
        windowTimeout.Text = Int(game["window_timeout_sec"], 90).ToString();
        settleRounds.Text = Int(game["max_settle_rounds"], 300).ToString();
        gracefulTimeout.Text = Int(game["graceful_timeout_sec"], 10).ToString();
        forceClose.IsChecked = Flag(game["force_after_timeout"], true);
        SyncControls();
    }

    private async void ConfigSaved(string section)
    {
        if (!loadedConfig || savingGame || section is not ("game" or "settings")) return;
        try
        {
            game = await Config(session, "game");
            ApplyGameConfig();
            if (section == "settings") await freight.ApplyArrivalTimeoutAsync(game["arrival_timeout_seconds"]);
            var workflow = await Config(session, "workflow");
            closeOnFailure = Flag(workflow["close_on_failure"]);
        }
        catch (Exception ex) { Notice(ex.Message); }
    }

    private void WireTaskDrag(string key, ListBoxItem item, Border handle)
    {
        Point? origin = null;
        handle.PreviewMouseLeftButtonDown += (_, e) =>
        {
            if (!loadedConfig || Locked) return;
            e.Handled = true;
            item.IsSelected = true;
            item.Focus();
            if (handle.CaptureMouse()) origin = e.GetPosition(TaskRail);
        };
        handle.PreviewMouseLeftButtonUp += (_, _) => handle.ReleaseMouseCapture();
        handle.LostMouseCapture += (_, _) => origin = null;
        handle.PreviewMouseMove += (_, e) =>
        {
            if (origin is not { } start || e.LeftButton != MouseButtonState.Pressed || Locked) return;
            var offset = e.GetPosition(TaskRail) - start;
            if (Math.Abs(offset.X) < SystemParameters.MinimumHorizontalDragDistance &&
                Math.Abs(offset.Y) < SystemParameters.MinimumVerticalDragDistance) return;
            handle.ReleaseMouseCapture();
            try { DragDrop.DoDragDrop(handle, new DataObject(typeof(TaskDrag), key), DragDropEffects.Move); }
            finally { TaskDropIndicator.Visibility = Visibility.Collapsed; }
        };
    }

    private int TaskInsertionIndex(double y)
    {
        for (int i = 0; i < order.Count; i++)
        {
            var card = rail[order[i]].Item;
            if (y < card.TranslatePoint(new Point(0, card.ActualHeight / 2), TaskRail).Y) return i;
        }
        return order.Count;
    }

    private void TaskRailDragOver(object sender, DragEventArgs e)
    {
        e.Handled = true;
        e.Effects = DragDropEffects.None;
        if (Locked || !e.Data.GetDataPresent(typeof(TaskDrag)) || order.Count == 0)
        {
            TaskDropIndicator.Visibility = Visibility.Collapsed;
            return;
        }
        int index = TaskInsertionIndex(e.GetPosition(TaskRail).Y);
        bool afterLast = index == order.Count;
        var card = rail[order[afterLast ? index - 1 : index]].Item;
        var position = card.TranslatePoint(new Point(37, afterLast ? card.ActualHeight - 1 : 1), TaskRail);
        Canvas.SetLeft(TaskDropIndicator, position.X);
        Canvas.SetTop(TaskDropIndicator, index == 0 ? Math.Max(0, position.Y) : position.Y);
        TaskDropIndicator.Width = Math.Max(1, card.ActualWidth - 38);
        TaskDropIndicator.Visibility = Visibility.Visible;
        e.Effects = DragDropEffects.Move;
    }

    private void TaskRailDragLeave(object sender, DragEventArgs e) => TaskDropIndicator.Visibility = Visibility.Collapsed;

    private void TaskRailDrop(object sender, DragEventArgs e)
    {
        TaskDropIndicator.Visibility = Visibility.Collapsed;
        if (Locked || e.Data.GetData(typeof(TaskDrag)) is not string key) return;
        int from = order.IndexOf(key);
        if (from < 0) return;
        int to = TaskInsertionIndex(e.GetPosition(TaskRail).Y);
        if (to > from) to--;
        e.Effects = DragDropEffects.Move;
        e.Handled = true;
        if (from != to) ReorderTasks(from, to);
    }

    private JsonObject Rewards()
    {
        var rewards = new JsonObject();
        foreach (var (id, _, check) in rewardOptions)
            rewards[id] = check.IsChecked == true;
        return rewards;
    }

    private async Task SaveWorkflowOrder()
    {
        pendingOrderSaves++;
        RefreshOrderSaveStatus();
        try
        {
            await PersistWorkflowOrder();
            orderSaveError = "";
        }
        catch (Exception ex) { orderSaveError = ex.Message; }
        finally
        {
            pendingOrderSaves--;
            RefreshOrderSaveStatus();
        }
    }

    private async void RetryOrderSave(object sender, RoutedEventArgs e)
    {
        if (!Locked && loadedConfig && pendingOrderSaves == 0) await SaveWorkflowOrder();
    }

    private void RefreshOrderSaveStatus()
    {
        var failed = pendingOrderSaves == 0 && orderSaveError.Length > 0;
        Visible(RetryOrder, failed);
        RetryOrder.IsEnabled = !Locked;
        OrderSaveStatus.ToolTip = failed ? orderSaveError : null;
        Announce(OrderSaveStatus, pendingOrderSaves > 0 ? "正在保存流程调整…" : failed ? "流程调整未保存" : "");
    }

    private async Task PersistWorkflowOrder()
    {
        await workflowSaves.WaitAsync();
        try
        {
            var taskOrder = order.ToArray();
            var enabled = EnabledSteps();
            var orderChanged = savedTaskOrder?.SequenceEqual(taskOrder) != true;
            var enabledChanged = savedEnabledSteps?.SetEquals(enabled) != true;
            if (!orderChanged && !enabledChanged) return;

            var patch = new JsonObject();
            if (orderChanged) patch["task_order"] = Array(taskOrder);
            if (enabledChanged)
            {
                patch["enabled"] = Array(enabled);
                patch["auto_prison_enabled"] = enabled.Contains("prison_management");
            }
            try { await Save(session, "workflow", patch); }
            catch
            {
                // A lost response leaves the attempted fields unconfirmed.
                if (orderChanged) savedTaskOrder = null;
                if (enabledChanged) savedEnabledSteps = null;
                throw;
            }
            savedTaskOrder = taskOrder;
            savedEnabledSteps = enabled.ToHashSet();
        }
        finally { workflowSaves.Release(); }
    }

    private async Task PersistWorkflowPatch(JsonObject patch)
    {
        if (!loadedConfig) return;
        await workflowSaves.WaitAsync();
        try { await Save(session, "workflow", patch); }
        finally { workflowSaves.Release(); }
    }

    private UIElement BuildStartup()
    {
        var panel = EditorPanel("启动客户端并等待游戏主界面就绪。");
        panel.Children.Add(Label("游戏客户端", true));
        panel.Children.Add(gamePathLabel);
        panel.Children.Add(autoLaunch);
        panel.Children.Add(Label("等待与识别", true));
        Row(panel, "窗口等待上限（秒）", windowTimeout);
        Row(panel, "主界面识别轮次", settleRounds);
        var settings = Button("游戏与启动设置", () => session.Go("game_settings"));
        settings.HorizontalAlignment = HorizontalAlignment.Left;
        panel.Children.Add(settings);
        return Scroll(panel);
    }

    private UIElement BuildRewards()
    {
        var panel = EditorPanel("按下列顺序执行勾选的环节。");
        foreach (var (id, _, check) in rewardOptions)
        {
            if (id == "commission_dispatch") check.ToolTip = "领取到期委托的奖励，再用原队员和时长派遣。";
            panel.Children.Add(check);
            check.Click += async (_, _) =>
            {
                if (!loadedConfig || Locked) return;
                var snapshot = Rewards();
                Notice("", "rewards");
                SyncControls();
                try { await SaveRewards(snapshot); }
                catch (Exception ex) { Notice($"奖励设置未保存：{ex.Message}", "rewards"); }
                finally { SyncControls(); }
            };
        }
        return Scroll(panel);
    }

    private UIElement BuildClose()
    {
        var panel = EditorPanel("先尝试正常退出。强制结束仅适用于已验证的游戏进程。");
        Row(panel, "等待退出时间（秒）", gracefulTimeout);
        panel.Children.Add(forceClose);
        return Scroll(panel);
    }

    private static StackPanel EditorPanel(string description)
    {
        var panel = new StackPanel { Margin = new Thickness(0, 0, 8, 8), MaxWidth = 620, HorizontalAlignment = HorizontalAlignment.Left };
        var introduction = Label(description);
        introduction.SetResourceReference(StyleProperty, "CaptionStyle");
        panel.Children.Add(introduction);
        return panel;
    }

    private async void SaveSelected(object sender, RoutedEventArgs e)
    {
        if (Locked) return;
        var task = selected;
        savingParameters = true;
        SyncControls();
        try
        {
            switch (task)
            {
                case "trade": await freight.SaveAsync(); break;
                case "battle":
                    await battle.LoadAsync();
                    await battle.SaveAsync();
                    break;
                case "rewards": await SaveRewards(Rewards()); break;
                case "prison_management": return;
                default:
                    var patch = task == "startup" ? Startup() : CloseGame();
                    patch.Remove("round_interval_sec");
                    if (task == "startup") patch["executable_path"] = gamePath;
                    await PersistGamePatch(patch);
                    break;
            }
            Notice("", task);
            if (task == "trade") RefreshFreightError();
        }
        catch (Exception ex)
        {
            Notice($"参数未保存：{ex.Message}", task);
            Error(this, "参数未保存", ex);
        }
        finally
        {
            savingParameters = false;
            SyncControls();
        }
    }

    private async Task SaveRewards(JsonObject snapshot)
    {
        await PersistWorkflowPatch(new JsonObject { ["reward_components"] = snapshot });
        savedRewards = snapshot;
    }

    private readonly System.Threading.SemaphoreSlim gameSaves = new(1, 1);

    private void BindLifecycleSettings()
    {
        BindCheck(autoLaunch, "launch_if_not_running", "startup");
        BindCheck(forceClose, "force_after_timeout", "close");
        BindNumber(windowTimeout, "window_timeout_sec", "startup", "窗口等待上限", 1, 600);
        BindNumber(settleRounds, "max_settle_rounds", "startup", "主界面识别轮次", 1, 3600);
        BindNumber(gracefulTimeout, "graceful_timeout_sec", "close", "等待退出时间", 0, 120);

        void BindCheck(CheckBox control, string key, string task) => control.Click += async (_, _) =>
        {
            SyncControls();
            await TrySave(key, task, () => JsonValue.Create(control.IsChecked == true));
        };

        void BindNumber(TextBox control, string key, string task, string label, int min, int max)
        {
            control.TextChanged += (_, _) =>
            {
                if (loadedConfig && !loadingConfig) SyncControls();
            };
            control.LostKeyboardFocus += async (_, _) =>
                await TrySave(key, task, () => JsonValue.Create(Number(control, label, min, max)));
        }

        async Task TrySave(string key, string task, Func<JsonNode?> read)
        {
            if (!loadedConfig || Locked) return;
            try
            {
                var value = read();
                if (!JsonNode.DeepEquals(game[key], value)) await PersistGamePatch(new JsonObject { [key] = value });
                Notice("", task);
            }
            catch (Exception ex) { Notice(ex.Message, task); }
            finally { SyncControls(); }
        }
    }

    private async Task PersistGamePatch(JsonObject patch)
    {
        await gameSaves.WaitAsync();
        savingGame = true;
        try
        {
            var response = await Save(session, "game", patch);
            if (response["value"] is JsonObject value) game = Clone(value);
        }
        finally
        {
            savingGame = false;
            gameSaves.Release();
        }
    }

    private JsonObject Startup() => new()
    {
        ["executable_path"] = gamePath.Length == 0 ? null : JsonValue.Create(gamePath),
        ["launch_if_not_running"] = autoLaunch.IsChecked == true,
        ["window_timeout_sec"] = Number(windowTimeout, "窗口等待上限", 1, 600),
        ["max_settle_rounds"] = Number(settleRounds, "主界面识别轮次", 1, 3600),
        ["round_interval_sec"] = 1.0
    };

    private JsonObject CloseGame() => new()
    {
        ["graceful_timeout_sec"] = Number(gracefulTimeout, "等待退出时间", 0, 120),
        ["force_after_timeout"] = forceClose.IsChecked == true
    };

    private static int Number(TextBox field, string label, int min, int max) =>
        int.TryParse(field.Text, out var value) && value >= min && value <= max
            ? value : throw new InvalidOperationException($"{label}须填写 {min} 至 {max} 的整数。");

    private async void ToggleRun(object sender, RoutedEventArgs e) => await RunOrStop();

    private async Task RunOrStop()
    {
        if (workflowActive)
        {
            await StopWorkflow();
            return;
        }

        var shellAllowsNavigation = CaptureStartNavigation?.Invoke();
        var workspaceAtStart = workspaceRevision;
        await StartWorkflow(pointerNavigation,
            () => workspaceAtStart == workspaceRevision && shellAllowsNavigation?.Invoke() == true);
    }

    private async Task StartWorkflow(bool animate, Func<bool>? canNavigate = null)
    {
        if (Locked || !loadedConfig) return;
        var keys = EnabledSteps();
        if (RunBlockReason(keys).Length > 0) return;
        runtimeSubmissionIdentity = new object();
        submitting = true;
        followFirstStep = true;
        animateRunEntry = animate;
        SyncControls();
        RuntimeStatusChanged?.Invoke();
        var validation = "";
        var validationTask = "";
        try
        {
            var steps = new JsonArray();
            JsonObject? trade = null;
            JsonObject? battleInputs = null;
            foreach (var key in keys)
            {
                validationTask = key;
                validation = Titles[key];
                JsonObject inputs;
                switch (key)
                {
                    case "trade":
                        await freight.LoadAsync();
                        await freight.RefreshSharedMarketAsync();
                        inputs = trade = freight.CollectInputs();
                        break;
                    case "battle":
                        await battle.LoadAsync();
                        inputs = battleInputs = battle.CollectInputs();
                        break;
                    case "startup":
                        inputs = Startup();
                        if (Flag(inputs["launch_if_not_running"]) && Text(game["target_executable_path"]).Length == 0)
                        {
                            if (gamePath.Trim().Length == 0) throw new InvalidOperationException("游戏路径为空，请到设置中填写或点击检测。");
                            var validated = await session.CallAsync("validate_executable", new { path = gamePath });
                            if (!Flag(validated["valid"])) throw new InvalidOperationException("游戏路径无效，请选择雷索纳斯.exe。");
                        }
                        break;
                    case "close": inputs = CloseGame(); break;
                    case "prison_management": inputs = new JsonObject(); break;
                    default:
                        inputs = Rewards();
                        if (!inputs.Any(x => Flag(x.Value)))
                            throw new InvalidOperationException("请至少勾选一个奖励领取环节。");
                        break;
                }
                steps.Add(new JsonObject { ["id"] = key, ["inputs"] = inputs });
                Notice("", key);
            }
            validationTask = "";
            validation = "保存设置";
            if (trade != null) await freight.SaveAsync();
            if (keys.Contains("battle")) await battle.SaveAsync();
            await PersistWorkflowOrder();
            if (hostBusy || workflowActive || shuttingDown || session.IsShuttingDown) return;
            orderSaveError = "";
            validation = "启动流程";
            PrepareRun(keys, trade, battleInputs);
            RuntimeStatusChanged?.Invoke();
            var response = await session.CallAsync("run_workflow", new { steps, options = new { close_on_failure = closeOnFailure } });
            if (!Flag(response["accepted"]))
                throw new InvalidOperationException(Text(response["message"], "执行端未开始流程。"));
        }
        catch (Exception ex)
        {
            var detail = $"{validation}：{ex.Message}";
            if (validation == "启动流程" && (workflowActive || runOutcome.Length > 0)) return;
            if (validation == "启动流程")
            {
                runOutcome = "failed";
                RunStatusMessage = detail;
                OperationMessage = "";
                SetInnerProgress(null);
                AppendLog(detail);
                SetFailure(detail);
            }
            else if (validationTask.Length > 0)
            {
                Notice(detail, validationTask);
                if (canNavigate?.Invoke() == true)
                    OpenStep(validationTask, animate, focus: true);
            }
            else Error(this, "流程未启动", new InvalidOperationException(detail, ex));
            return;
        }
        finally
        {
            submitting = false;
            runtimeSubmissionIdentity = null;
            if (!workflowActive) followFirstStep = false;
            SyncControls();
            RuntimeStatusChanged?.Invoke();
        }

        if (canNavigate?.Invoke() == true)
            session.Go("runtime");
    }

    internal async Task StopWorkflow()
    {
        if (!CanStopRuntimeWorkflow) return;
        var requestedWorkflow = workflowId;
        cancelling = true;
        runtimeStopError = "";
        runtimeStopRejected = false;
        SyncControls();
        RuntimeStatusChanged?.Invoke();
        try
        {
            var response = await session.CallAsync("cancel", new { });
            if (!workflowActive || workflowId != requestedWorkflow) return;
            if (!Flag(response["accepted"], true))
            {
                runtimeStopRejected = true;
                throw new InvalidOperationException(Text(response["message"], "执行端未接受停止请求。"));
            }
            if (workflowActive && !stopping && Flag(response["stopping"]))
            {
                stopping = true;
                MarkStopping();
            }
        }
        catch (Exception ex)
        {
            if (workflowActive && workflowId == requestedWorkflow)
            {
                runtimeStopError = ex.Message;
                Error(this, "停止流程失败", ex);
            }
        }
        finally
        {
            cancelling = false;
            SyncControls();
            RuntimeStatusChanged?.Invoke();
        }
    }

    private bool Locked => hostBusy || workflowActive || submitting || savingParameters || loadingConfig || shuttingDown;

    private void RefreshFreightError()
    {
        if (freight.IsSaving)
        {
            SyncControls();
            return;
        }
        try
        {
            if (freight.IsReady) _ = freight.CollectInputs();
            if (freight.IsReady) freightError = "";
        }
        catch (Exception ex) { freightError = ex.Message; }
        Notice("", "trade");
        SyncControls();
    }

    private void SyncControls()
    {
        TaskRail.IsEnabled = loadedConfig;
        var canEdit = loadedConfig && !Locked;
        var steps = EnabledSteps();
        RefreshOverview(canEdit, steps.Length);
        autoLaunch.IsEnabled = forceClose.IsEnabled = canEdit;
        foreach (var option in rewardOptions) option.Check.IsEnabled = canEdit;
        windowTimeout.IsReadOnly = settleRounds.IsReadOnly = gracefulTimeout.IsReadOnly = !canEdit;
        freight.SetEditingEnabled(canEdit);
        battle.SetEditingEnabled(canEdit);
        var ready = loadedConfig && (selected switch
        {
            "trade" => freight.IsReady,
            "battle" => battle.IsReady,
            _ => true
        });
        var dirty = ready && ParametersDirty(selected);
        var autoSaving = selected == "battle" && battle.IsSaving || selected == "trade" && freight.IsSaving;
        var loadFailed = !ready && loadedConfig && !loadingConfig && (selected == "trade" && freightError.Length > 0 ||
            selected == "battle" && parameterErrors.GetValueOrDefault("battle", "").Length > 0);
        Visible(RetryParameters, loadFailed);
        RetryParameters.IsEnabled = retryingParameters.Length == 0;
        Visible(RetryConfig, !session.ConnectionFailed && !loadedConfig && configError.Length > 0);
        Visible(SaveParameters, selected != "prison_management");
        SaveParameters.IsEnabled = canEdit && dirty && !autoSaving;
        var editState = !ready || selected == "prison_management" ? "" : workflowActive ? "流程运行中 · 参数只读" :
            savingParameters || autoSaving ? "正在保存…" : dirty ? "有未保存修改" : "已保存";
        Visible(EditState, editState.Length > 0);
        Announce(EditState, editState);
        var reason = RunBlockReason(steps);
        var canRun = loadedConfig && !Locked && reason.Length == 0;
        RunButton.IsEnabled = workflowActive ? CanStopRuntimeWorkflow : canRun;
        RunButton.Content = workflowActive ? (runtimeStopRejected && !cancelling ? "重试停止" :
            stopping || cancelling ? "停止中…" : "停止流程") : "运行流程";
        Visible(RunDetails, hasRun && workspace != Workspace.Runtime);
        UpdateRunNotice(reason);
        RunButton.ToolTip = stopping ? "等待执行端确认停止" : reason.Length > 0 ? reason : null;
        UpdateRunSummary();
        LocateStep.IsEnabled = workflowActive && stepRows.ContainsKey(activeStep);
        UpdateParameterNotice();
        RefreshOrderSaveStatus();
    }

    private string[] EnabledSteps() => order.Where(key => rail[key].Check.IsChecked == true).ToArray();

    private string RunBlockReason(string[] steps) =>
        session.RuntimeBlockReason.Length > 0 ? session.RuntimeBlockReason :
        hostBusy && !workflowActive ? "当前有其他任务在执行。" :
        !loadedConfig || workflowActive ? configError :
        steps.Length == 0 ? "请至少启用一个步骤。" :
        steps.Contains("trade") && freight.IsSaving ? "正在保存货运参数。" :
        steps.Contains("trade") && freightError.Length > 0 ? $"货运参数需修正：{freightError}" :
        steps.Contains("rewards") && !Rewards().Any(x => Flag(x.Value)) ? "请选择至少一种奖励。" :
        steps.Contains("prison_management") && !Flag(game["use_input_bridge"])
            ? "整顿中心自动经营需要在「设置 → 游戏与启动」中开启「使用桥接输入器」。" : "";

    private bool ParametersDirty(string task) => task switch
    {
        "trade" => freight.HasUnsavedChanges,
        "battle" => battle.HasUnsavedChanges,
        "rewards" => !JsonNode.DeepEquals(savedRewards, Rewards()),
        "prison_management" => false,
        "startup" => autoLaunch.IsChecked != Flag(game["launch_if_not_running"], true) ||
            DifferentNumber(windowTimeout, game["window_timeout_sec"], 90) ||
            DifferentNumber(settleRounds, game["max_settle_rounds"], 300),
        _ => forceClose.IsChecked != Flag(game["force_after_timeout"], true) ||
            DifferentNumber(gracefulTimeout, game["graceful_timeout_sec"], 10)
    };

    private static bool DifferentNumber(TextBox field, JsonNode? saved, int fallback) =>
        !int.TryParse(field.Text, out var number) || number != Int(saved, fallback);

    private void Notice(string text, string? task = null)
    {
        parameterErrors[task ?? selected] = text;
        UpdateParameterNotice();
    }

    private void UpdateParameterNotice()
    {
        var text = parameterErrors.GetValueOrDefault(selected, "");
        if (text.Length == 0 && selected == "trade") text = freightError;
        Visible(ParameterNotice, text.Length > 0);
        Announce(ParameterNotice, text);
    }

    private static void Announce(TextBlock target, string text)
    {
        if (target.Text == text) return;
        target.Text = text;
        if (target.IsVisible)
            (UIElementAutomationPeer.FromElement(target) ?? UIElementAutomationPeer.CreatePeerForElement(target))
                ?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private void OpenSettings(object sender, RoutedEventArgs e) => session.Go("settings");
    private void OpenTradePreview(object sender, RoutedEventArgs e) => session.Go("trade_preview");

    private void WorkspaceTabChanged(object sender, SelectionChangedEventArgs e)
    {
        if (e.Source != RuntimeTabs) return;
        if (workspace == Workspace.Runtime)
            workspaceRevision++;
        if (PlanTab != null && PlanPanel != null && RuntimeTabs.SelectedItem == PlanTab) RenderRuntimePlan();
        else if (LogTab != null && RuntimeTabs.SelectedItem == LogTab && FollowLog?.IsChecked == true) LogOutput.ScrollToEnd();
        if (workspace == Workspace.Runtime && pointerNavigation &&
            RuntimeTabs.SelectedItem is TabItem { Content: FrameworkElement content })
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
            {
                if (workspace == Workspace.Runtime && RuntimeTabs.SelectedContent == content && pointerNavigation)
                    SurfaceMotion.Reveal(content);
            }));
    }

    private void FollowLogChanged(object sender, RoutedEventArgs e)
    {
        if (FollowLog.IsChecked == true) LogOutput.ScrollToEnd();
    }

    private void CopyLog(object sender, RoutedEventArgs e)
    {
        try { if (LogOutput.Text.Length > 0) Clipboard.SetText(LogOutput.Text); }
        catch (Exception ex) { Error(this, "日志未复制", ex); }
    }
}
