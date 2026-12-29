using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Threading;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView : UserControl
{
    private const string Player = "player_data_refresh";
    private const string Recruit = "recruit_history";
    private RecruitPanel? _recruitPanel;
    private const string Trade = "trade_preview";
    private const string Carriages = "read_train_carriage_counts";
    private const string Team = "team_recommendation";
    private const string Dive = "consciousness_deep_dive";
    private const string Witches = "witches";
    private const string BsTower = "bstower";
    private const string Calculation = "calculation_recording";
    private const string Scuffle = "eternal_scuffle";
    private const string Affix = "affix_refresh";
    private const string Rewards = "daily_rewards";
    private const string Prison = "prison_management";
    private const string Island = "island_decoration";
    private const string PrisonRef = "tasks:run_prison_management_pc.yaml:run_prison_management_pc";
    private const string Developer = "deep_dive_developer";

    private const string PlayerRefreshRef = "tasks:player_data_pc.yaml:player_data_refresh";
    private const string PlayerCacheRef = "tasks:player_data_pc.yaml:player_data_get_latest";
    private const string TradeRef = "tasks:preview_trade_plan_pc.yaml:preview_trade_plan_pc";
    private const string CarriagesRef = "tasks:read_train_carriage_counts_pc.yaml:read_train_carriage_counts_pc";
    private const string TeamRef = "tasks:team_recommendation_pc.yaml:team_recommendation_pc";
    private const string DiveLoopRef = "tasks:consciousness_deep_dive_loop_pc.yaml:consciousness_deep_dive_loop_pc";
    private const string DivePlannedRef = "tasks:consciousness_deep_dive_planned_run_pc.yaml:consciousness_deep_dive_planned_run_pc";
    private const string DiveScanRef = "tasks:consciousness_deep_dive_scan_pc.yaml:consciousness_deep_dive_scan_pc";
    private const string DivePlanRef = "tasks:consciousness_deep_dive_plan_pc.yaml:consciousness_deep_dive_plan_pc";
    private const string CalculationRef = "tasks:calculation_recording_pc.yaml:calculation_recording_pc";
    private const string WitchesRef = "tasks:witches_pc.yaml:witches_pc";
    private const string BsTowerRef = "tasks:bstower_pc.yaml:bstower_pc";
    private const string ScuffleRef = "tasks:eternal_scuffle_pc.yaml:eternal_scuffle_pc";
    private const string AffixRunRef = "tasks:affix_refresh_pc.yaml:affix_refresh_pc";
    private const string AffixReadRef = "tasks:affix_refresh_pc.yaml:affix_refresh_read_pc";
    private const string DailyRef = "tasks:daily_rewards_pc.yaml:collect_daily_mission_rewards_pc";
    private const string BattlePassRef = "tasks:daily_rewards_pc.yaml:collect_battle_pass_rewards_pc";

    private sealed record ToolDefinition(string Id, string Label, string Group, string Glyph,
        string Summary, string Description, string Keywords)
    {
        public bool IsDataTool => Group == DataGroup;
    }

    private const string DataGroup = "数据与规划";
    private const string ActivityGroup = "活动与养成";
    private static readonly ToolDefinition[] ToolList =
    [
        new(Player, "用户数据", DataGroup, "\uE77B", "刷新账号数据，查看本地快照。",
            "从游戏刷新所选数据，或查看本地数据快照。", "库存 仓库 监狱 疲劳 角色 缓存"),
        new(Recruit, "抽卡数据统计", DataGroup, "\uE9D2", "查看五星出货率、卡池明细和称号卡。",
            "开启桥接输入器并停在游戏主界面即可同步。也可以离线导入 JSON。", "招募 五星 卡池 欧气 称号 分享 导入 导出 JSON"),
        new(Trade, "货运试算", DataGroup, "\uE8EF", "按城市、行情和预算试算路线。",
            "按所选城市和参数计算货运方案。试算期间不会在游戏里买卖商品。", "跑商 商品 价格 利润 交易"),
        new(Carriages, "盘点列车车厢", DataGroup, "\uE7C0", "按车型统计列车和车库的车厢。",
            "请从站场主界面开始。盘点完成后返回站场。", "编组 挂载 车库 车辆 货运"),
        new(Team, "配队推荐", DataGroup, "\uE716", "用已有角色和装备匹配阵容。",
            "用最新角色和仓库装备数据匹配固定配队。只展示五名角色均满足最低觉醒要求的配队。", "编队 组队 仓库"),
        new(Dive, "识海深潜", ActivityGroup, "\uE81E", "完成整局循环，或接手当前关卡。",
            "从活动首页完成整局循环，或接手当前关卡。", "深潜 魔方"),
        new(Witches, "书林迷津", ActivityGroup, "\uE82D", "查看许可与进度，或按设定局数完成奇妙巡游。",
            "请开启桥接输入器，将游戏停在书林迷津活动页或未完成的对局中。", "奇妙巡游 禁书篇 撰文迷宫 书籍 火焰"),
        new(BsTower, "冬之塔", ActivityGroup, "\uE809", "按设定轮数自动爬塔，填 0 持续运行。",
            "请先开启桥接输入器，在游戏中打开冬之塔活动首页或进入塔内对局，再开始爬塔。游戏可保持后台运行。", "黑之塔 魔塔 爬塔 观测者之魂"),
        new(Calculation, "虚演刻录", ActivityGroup, "\uE958", "按目标进度挑战所选关卡。",
            "打开游戏内的关卡选择页后，可按目标进度挑战。战斗沿用当前编队和出牌设置。", "战斗 关卡"),
        new(Scuffle, "无垠乱斗", ActivityGroup, "\uE7FC", "按投币数和局数执行乱斗。",
            "从活动首页开始。每局领取奖励并返回首页后计入已完成局数。", "投币 结算"),
        new(Affix, "刷新词缀", ActivityGroup, "\uE72C", "读取当前词缀，或刷新到指定目标。",
            "先打开游戏内的词缀替换窗口。刷到目标会自动停止，由你手动替换。", "词缀刷新 装备 替换 候选"),
        new(Prison, "整顿中心经营", ActivityGroup, "\uE80F", "手动设置日常目标或自定义经营环节。",
            "沿用旧版经营配置，只执行所选目标或环节。这里的设置不影响工作流中的自动经营。", "监狱 囚犯 收菜 周订单 抓捕 采购"),
        new(Island, "蜃息岛装修", ActivityGroup, "\uE80F", "按预设补货、铺设，或回收方案外家具。",
            "请先进入自己的蜃息岛或装修商店。买卖需要启用桥接输入器。", "海岛 家具 设施 装饰 垃圾流 补货 回收"),
        new(Rewards, "日常奖励收集", ActivityGroup, "\uE8BF", "领取每日任务或通行证奖励。",
            "从站场主界面收集每日任务或通行证奖励，检查后返回主界面。", "每日 日常 通行证 红点 一键领取")
    ];

    private sealed record ToolAction(string Label, string TaskRef, string Mode, Func<JsonObject> Inputs,
        string InitialHeadline, Func<Task>? BeforeRun = null, Func<bool>? Valid = null);

    private sealed class ToolPage(string title, FrameworkElement editor, params ToolAction[] actions)
    {
        private readonly Dictionary<string, Report> _reports = new(StringComparer.Ordinal);

        internal string Title { get; } = title;
        internal FrameworkElement Editor { get; } = editor;
        internal ToolAction[] Actions { get; } = actions;
        internal Option<int>[] Modes { get; init; } = [];
        internal Action<int>? ModeChanged { get; init; }
        internal Action<bool>? SetEditable { get; init; }
        internal Func<int, FrameworkElement?>? ResultContent { get; init; }
        internal int Mode { get; set; }
        internal ToolAction Action => Actions[Mode];
        internal Report? CurrentReport => ReportFor(Action);
        internal HashSet<string> OpenReports { get; } = new(StringComparer.Ordinal);

        internal Report? ReportFor(ToolAction action) => _reports.GetValueOrDefault(action.Mode);
        internal void SetReport(ToolAction action, Report report) => _reports[action.Mode] = report;
    }

    private sealed record Report(string State, string Headline, string Reason = "",
        IReadOnlyList<(string Label, string Value)>? Facts = null,
        IReadOnlyList<DetailGroup>? Groups = null,
        (string Label, double Done, double Total, string Unit)? Meter = null,
        bool AwaitingGameConfirmation = false, DiveScene? Dive = null, JsonObject? Parade = null);

    private sealed record DetailGroup(string Name, IReadOnlyList<(string Label, string Value)> Rows);

    private sealed class ToolRun(string pageId, ToolAction action, JsonObject inputs)
    {
        internal string PageId { get; } = pageId;
        internal string HostTaskId => PageId == Developer ? Dive : PageId;
        internal ToolAction Action { get; } = action;
        internal JsonObject Inputs { get; } = inputs;
        internal JsonObject Progress { get; private set; } = new();
        internal string Cid { get; set; } = "";
        internal bool RequestSent { get; set; }
        internal bool HostAccepted { get; set; }
        internal bool CanCancel { get; set; }
        internal bool IsStopping { get; set; }
        internal bool CancelPending { get; set; }
        internal bool IsDisconnected { get; set; }
        internal string CancelError { get; set; } = "";
        internal bool RoundStopPending { get; set; }
        internal bool RoundStopAccepted { get; private set; }
        internal string RoundStopError { get; set; } = "";
        internal string? RoundStopLabel => PageId != BsTower || IsStopping ? null
            : RoundStopAccepted ? "已申请本轮后停止" : RoundStopPending ? "正在申请…"
            : RoundStopError.Length > 0 ? "重试本轮后停止" : "完成本轮后停止";
        internal string RoundStopNotice => IsStopping ? ""
            : RoundStopAccepted ? "已申请完成本轮后停止，本轮结算后不再开新局。"
            : RoundStopPending ? "正在申请完成本轮后停止，等待执行端确认。" : RoundStopError;

        internal void AcceptRoundStop()
        {
            RoundStopAccepted = true;
            RoundStopError = "";
        }

        internal string LastStage { get; set; } = "";
        internal int TradeSequence { get; set; } = -1;
        internal DiveSceneReader? DiveReader { get; set; }
        internal Report? TerminalReport { get; set; }

        internal bool CanStop(bool hostUnavailable) =>
            CanCancel && !IsStopping && !CancelPending && !IsDisconnected && !hostUnavailable;

        internal void Observe(JsonObject sample, bool replace)
        {
            if (replace)
                Progress = (JsonObject)sample.DeepClone();
            else
                Merge(Progress, sample);
            var stage = Field(sample, "stage");
            if (stage.Length > 0 && stage is not ("failed" or "cancelled" or "completed" or "stopped"))
                LastStage = stage;
        }
    }

    private readonly DesktopSession _session;
    private readonly Dictionary<string, ToolPage> _pages = new(StringComparer.Ordinal);
    private readonly Dictionary<string, ToolDefinition> _navigation = ToolList.ToDictionary(tool => tool.Id, StringComparer.Ordinal);
    private readonly JsonObject _pendingConfig = new();
    private readonly HashSet<string> _invalidConfigDrafts = new(StringComparer.Ordinal);
    private readonly SemaphoreSlim _configSave = new(1, 1);
    private readonly DispatcherTimer _configTimer;
    private JsonObject _toolConfig = new();
    private bool _hostBusy;
    private bool _hostWorkflowActive;
    private bool _hostShuttingDown;
    private bool DeveloperAvailable { get; set; }
    private string _selected = "";
    private bool _initialized;
    private bool _buildingPage;
    private bool _loading;
    private bool _loadFailed;
    private bool _changingPage;
    private ToolRun? _run;
    private ToolRun? _lastOperation;
    private ToolPage? _displayedPage;
    private int _displayedMode = -1;
    private bool _showingReport;
    private Report? _renderedReport;

    public ToolsView(DesktopSession session)
    {
        _session = session;
        InitializeComponent();

        _configTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(400) };
        _configTimer.Tick += async (_, _) => await SavePendingConfigAsync();

        InitializeCatalog();
        ReportToggle.Click += (_, _) => ToggleReport(PointerNavigation);
        RunButton.Click += async (_, _) =>
        {
            if (_selected == Island)
                await StartIslandActionAsync(0);
            else if (_pages.TryGetValue(_selected, out var page))
                await StartAsync(_selected, page.Action, PointerNavigation);
        };
        IslandRecycleButton.Click += async (_, _) => await StartIslandActionAsync(1);
        StopAfterRoundButton.Click += async (_, _) => await StopAfterRoundAsync();
        StopButton.Click += async (_, _) => await StopAsync();
        RetryButton.Click += async (_, _) => await LoadAsync();
        Loaded += async (_, _) => await LoadAsync();
        _session.Subscribe(Receive, "state", "progress", "result", "failure", "log");
        _session.ErrorReported += (title, error) =>
        {
            if (title != "后端连接中断")
                return;
            var run = _run;
            _run = null;
            _hostBusy = _hostWorkflowActive = false;
            _hostShuttingDown = true;
            if (run is not null)
            {
                run.IsDisconnected = true;
                SetTerminalReport(run, new Report("failed", title, error.Message));
            }
            _affixLogTimer?.Stop();
            SetNotice(title, error: true);
            RefreshReport();
            UpdateControls();
        };
        // A view created after handshake must also see the developer catalog
        // and busy flags. Later partial states arrive through the subscription.
        if (_session.LastState["tasks"] is JsonArray) ApplyState(_session.LastState);
    }

    private bool IsOccupied => _run is not null || _hostBusy || _hostWorkflowActive;
    private bool CanEdit => _initialized && !IsOccupied && !_hostShuttingDown;
    private bool CanRun => CanEdit && _session.RuntimeBlockReason.Length == 0;
    // Keep the parade report read-only even after the host returns to idle.
    private bool ShowingWitchesRunReport => _selected == Witches && _showingReport && _displayedPage?.Action.Mode == "run";
    internal bool HasUpdateBlockingRun => IsOccupied;
    internal bool HasUpdateBlockingDraft => _pendingConfig.Count > 0 || _invalidConfigDrafts.Count > 0 ||
        _configSave.CurrentCount == 0 || _freight is { HasUnsavedChanges: true } or { IsSaving: true };

    private static bool HasDeveloperTools(JsonNode? tasks)
    {
        var scan = false;
        var plan = false;
        foreach (var row in Objects(tasks))
        {
            if (Field(row, "role") != "developer") continue;
            var reference = Field(row, "task_ref");
            scan |= reference == DiveScanRef;
            plan |= reference == DivePlanRef;
            if (scan && plan) return true;
        }
        return false;
    }

    private async Task LoadAsync()
    {
        if (_loading)
            return;
        if (_initialized)
        {
            if (IsDetailVisible && !_pages.ContainsKey(_selected))
                OpenTool(_selected, animate: false);
            else if (_selected == Trade && !_freight.IsReady)
                await LoadFreightAsync();
            return;
        }

        _loading = true;
        _loadFailed = false;
        SetNotice("正在读取工具设置…");
        RefreshActions();
        try
        {
            _toolConfig = await _session.ReadInitialConfigAsync("tools");
            if (_session.LastState["tasks"] is not JsonArray ||
                !_session.LastState.ContainsKey("runtime_preparing") && Field(_session.LastState, "tasks_error").Length > 0)
                await _session.CallAsync("get_state");
            _initialized = true;
            SetNotice("");
            if (IsDetailVisible)
                OpenTool(_selected, animate: false);
        }
        catch (Exception error)
        {
            _loadFailed = true;
            SetNotice("读取工具设置失败：" + error.Message, error: true);
        }
        finally
        {
            _loading = false;
            UpdateControls();
        }
    }

    // Only the selected editor needs controls, catalogs and result surfaces. Keep
    // the page once built so returning to it restores drafts, mode and reports.
    private void EnsureToolPage(string id)
    {
        if (!_initialized) return;
        ClearPageError();
        if (_pages.ContainsKey(id)) return;
        _buildingPage = true;
        try
        {
            var config = _toolConfig[id];
            _pages[id] = id switch
            {
                Player => BuildPlayer(_toolConfig["player_data"] ?? config),
                Recruit => BuildRecruit(),
                Trade => BuildTrade(),
                Carriages => new ToolPage("盘点列车车厢", new StackPanel(),
                    new ToolAction("开始盘点", CarriagesRef, "read", () => new JsonObject(), "正在盘点列车车厢……")),
                Team => BuildTeam(),
                Dive => BuildDive(_toolConfig["deep_dive"] ?? config),
                Witches => BuildWitches(config),
                BsTower => BuildBsTower(config),
                Calculation => BuildCalculation(config),
                Scuffle => BuildScuffle(config),
                Affix => BuildAffix(config),
                Rewards => BuildRewards(),
                Prison => BuildPrison(config),
                Island => BuildIslandDecoration(config),
                Developer => BuildDiveDeveloper(),
                _ => throw new InvalidOperationException($"未知工具 {id}")
            };
        }
        catch (Exception error)
        {
            _loadFailed = true;
            SetNotice("打开工具失败：" + error.Message, error: true);
        }
        finally { _buildingPage = false; }
    }

    private void ClearPageError()
    {
        if (!_initialized || !_loadFailed) return;
        _loadFailed = false;
        SetNotice("");
    }

    private void RefreshActions()
    {
        var page = _pages.GetValueOrDefault(_selected);
        var currentRun = _run is { } run && run.PageId == _selected && ReferenceEquals(run.Action, page?.Action);
        var report = _showingReport ? page?.CurrentReport : null;
        var awaitingAffixConfirmation = report?.AwaitingGameConfirmation == true;
        var showAction = _initialized && page is not null && !currentRun && !awaitingAffixConfirmation && !ShowingWitchesRunReport;
        var islandPage = _selected == Island ? page : null;
        var primary = islandPage?.Actions[0] ?? page?.Action;
        var label = primary?.Label ?? "";
        var retry = islandPage is null && report?.State is "failed" or "cancelled";
        RunButton.Visibility = showAction ? Visibility.Visible : Visibility.Collapsed;
        RunButton.Content = retry ? "重试" : label;
        AutomationProperties.SetName(RunButton, retry ? "重试" + label : label);
        RunButton.IsEnabled = showAction && CanRun && (_selected != Developer || DeveloperAvailable) &&
            (primary!.Valid?.Invoke() ?? true);
        IslandRecycleButton.Visibility = islandPage is not null && showAction ? Visibility.Visible : Visibility.Collapsed;
        IslandRecycleButton.IsEnabled = IslandRecycleButton.Visibility == Visibility.Visible && CanRun &&
            islandPage!.Actions[1].Valid?.Invoke() == true;
        RetryButton.Visibility = _loadFailed ? Visibility.Visible : Visibility.Collapsed;
        RetryButton.IsEnabled = !_loading && !_hostShuttingDown;
        var stopHadFocus = StopButton.IsKeyboardFocused;
        var roundStopHadFocus = StopAfterRoundButton.IsKeyboardFocused;
        StopAfterRoundButton.Visibility = _run?.RoundStopLabel is null ? Visibility.Collapsed : Visibility.Visible;
        StopAfterRoundButton.Content = _run?.RoundStopLabel;
        StopAfterRoundButton.IsEnabled = CanStopAfterRound();
        StopButton.Visibility = _run is not null ? Visibility.Visible : Visibility.Collapsed;
        StopButton.IsEnabled = CanStopCurrentTool();
        StopButton.Content = _run?.CancelError.Length > 0 ? "重试停止" : _run?.PageId == BsTower ? "立即停止" : "停止任务";
        RefreshFooter();
        RefreshCatalogCards();
        if (stopHadFocus && !StopButton.IsEnabled || roundStopHadFocus && !StopAfterRoundButton.IsEnabled)
        {
            if (OperationLink.IsVisible)
                OperationLink.Focus();
            else
                FocusReport();
        }
    }

    private void RefreshFooter()
    {
        var run = _run;
        var last = run ?? _lastOperation;
        var lastPage = last is not null && CanOpenTool(last.PageId) ? _pages.GetValueOrDefault(last.PageId) : null;
        var lastReport = last is not null ? lastPage?.ReportFor(last.Action) : null;
        var sameAction = last?.PageId == _selected && ReferenceEquals(lastPage?.Action, last?.Action);
        var showingLast = _showingReport && sameAction;

        var state = "";
        var detail = "";
        var brush = "CaptionBrush";
        if (run is not null)
        {
            var status = run.CancelError.Length > 0 ? "停止请求失败" : run.IsStopping ? "正在停止" : run.CanCancel ? "运行中" : "正在启动";
            state = (lastPage?.Title ?? "独立任务") + " · " + status;
            if (!showingLast && lastPage is not null && run.CanCancel && !run.IsStopping)
                detail = First(run.CancelError, run.RoundStopNotice, lastReport?.Headline ?? "");
            brush = run.CancelError.Length > 0 ? "ErrorBrush" : run.IsStopping ? "WarningBrush" : "AccentBrush";
        }
        else if (_hostShuttingDown)
        {
            state = "执行端不可用";
            brush = "WarningBrush";
        }
        else if (_hostWorkflowActive)
            state = "工作流程运行中";
        else if (_hostBusy)
            state = "执行端忙碌";
        else if (_session.RuntimeBlockReason is { Length: > 0 } reason)
        {
            state = reason;
            brush = "WarningBrush";
        }
        else if (lastReport is not null && !IsDetailVisible)
        {
            state = lastPage!.Title + " · " + StateLabel(lastReport.State);
            brush = StateBrush(lastReport.State);
        }

        FooterState.SetResourceReference(TextBlock.ForegroundProperty, brush);
        LiveText(FooterState, state);
        FooterDetail.Text = detail;
        FooterDetail.Visibility = detail.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        var showLink = lastPage is not null &&
            (run is not null ? !sameAction : !IsDetailVisible && lastReport is not null);
        OperationLink.Visibility = showLink ? Visibility.Visible : Visibility.Collapsed;
        OperationLink.Content = run is null ? "最近结果" : "查看进度";
        if (showLink)
            AutomationProperties.SetName(OperationLink, $"查看{lastPage!.Title}的{(run is not null ? "运行进度" : "最近结果")}");
        ActionBar.Visibility = state.Length > 0 || showLink || StopButton.Visibility == Visibility.Visible ||
            RunButton.Visibility == Visibility.Visible || RetryButton.Visibility == Visibility.Visible
            ? Visibility.Visible : Visibility.Collapsed;
    }

    private ToolPage BuildRecruit()
    {
        _recruitPanel = new RecruitPanel(_session.RootPath);
        return new ToolPage("抽卡数据统计", _recruitPanel.View,
            new ToolAction("同步抽卡数据", "tasks:recruit_history_pc.yaml:recruit_history", "run",
                () => new JsonObject(), "正在通过桥接读取各卡池记录……"));
    }

    private void UpdateControls()
    {
        var listDeveloper = _initialized && DeveloperAvailable;
        if (listDeveloper != _developerListed)
        {
            _developerListed = listDeveloper;
            FilterCatalog();
        }
        if (_selected == Developer && !DeveloperAvailable)
        {
            BackToCatalog(animate: false, restoreFocus: IsKeyboardFocusWithin);
            RuntimeStatusChanged?.Invoke();
            return;
        }
        if (_pages.TryGetValue(_selected, out var page))
        {
            var enabled = CanEdit && (_selected != Developer || DeveloperAvailable);
            if (page.SetEditable is { } update)
                update(enabled);
            else
                page.Editor.IsEnabled = enabled;
        }
        RefreshActions();
        RuntimeStatusChanged?.Invoke();
    }

    private async Task StartAsync(string pageId, ToolAction action, bool animate)
    {
        if (!CanRun || !IsDetailVisible || pageId != _selected || !_pages.TryGetValue(pageId, out var page) ||
            !ReferenceEquals(action, page.Action) || (pageId == Developer && !DeveloperAvailable) ||
            (_showingReport && page.CurrentReport?.AwaitingGameConfirmation == true) || ShowingWitchesRunReport ||
            action.Valid?.Invoke() == false)
            return;

        ToolRun? run = null;
        try
        {
            var runHadFocus = RunButton.IsKeyboardFocused;
            var inputs = action.Inputs();
            _configTimer.Stop();
            run = new ToolRun(pageId, action, inputs);
            _lastOperation = _run = run;
            page.SetReport(action, new Report("running", action.InitialHeadline));
            page.OpenReports.Add(action.Mode);
            BeginTool(run);
            RefreshReport();
            UpdateControls();
            if (animate)
                SurfaceMotion.Reveal(ReportSummary);
            if (runHadFocus)
                FocusReport();
            if (action.BeforeRun is not null)
                await action.BeforeRun();
            await FlushConfigAsync();
            if (!ReferenceEquals(_run, run))
                return;
            if (_session.RuntimeBlockReason is { Length: > 0 } blocked)
                throw new InvalidOperationException(blocked);

            run.RequestSent = true;
            var reply = await _session.CallAsync("run_tool", new { task_ref = action.TaskRef, inputs, mode = action.Mode });
            if (_run == run)
            {
                if (Bool(reply["accepted"]) == false)
                    throw new InvalidOperationException(First(Field(reply, "message"), "执行端未接受任务。"));
                run.HostAccepted = true;
                SetRunIdentity(run, reply);
                run.CanCancel = true;
                RefreshReport();
                UpdateControls();
            }
        }
        catch (Exception error)
        {
            if (run is null || ReferenceEquals(_run, run))
            {
                _run = null;
                var report = new Report("failed", "无法启动任务", error.Message);
                if (run is null)
                    page.SetReport(action, report);
                else
                    SetTerminalReport(run, report);
                page.OpenReports.Add(action.Mode);
                RefreshReport();
                UpdateControls();
            }
        }
    }

    private bool CanStopAfterRound() =>
        _run is { PageId: BsTower, Cid.Length: > 0, RoundStopPending: false, RoundStopAccepted: false }
        && CanStopCurrentTool();

    internal async Task StopAfterRoundAsync()
    {
        if (_run is not { } run || !CanStopAfterRound())
            return;
        run.RoundStopPending = true;
        run.RoundStopError = "";
        RefreshReport();
        UpdateControls();
        try
        {
            var reply = await _session.CallAsync("stop_after_round", new { cid = run.Cid });
            if (!ReferenceEquals(_run, run) || run.RoundStopAccepted)
                return;
            if (Field(reply, "cid") == run.Cid && Bool(reply["accepted"]) == true && Bool(reply["stop_after_round"]) == true)
                run.AcceptRoundStop();
            else
                run.RoundStopError = First(Field(reply, "message"), "执行端未确认完成本轮后停止，请重试。");
        }
        catch (Exception error)
        {
            if (ReferenceEquals(_run, run) && !run.RoundStopAccepted)
                run.RoundStopError = "未能确认完成本轮后停止，请重试。" + error.Message;
        }
        finally
        {
            run.RoundStopPending = false;
            if (ReferenceEquals(_run, run))
            {
                RefreshReport();
                UpdateControls();
            }
        }
    }

    private async Task StopAsync()
    {
        if (_run is not { } run || !CanStopCurrentTool())
            return;
        run.CancelPending = true;
        run.IsStopping = true;
        run.CancelError = "";
        RefreshReport();
        UpdateControls();
        try
        {
            var reply = await _session.CallAsync("cancel", new { });
            if (ReferenceEquals(_run, run) &&
                (Bool(Get(reply, "accepted")) == false || Bool(Get(reply, "cancel_requested")) == false))
                CancelFailed(run, First(Field(reply, "message"), "执行端未接受停止请求。"));
        }
        catch (Exception error)
        {
            if (_run == run)
                CancelFailed(run, error.Message);
        }
        finally
        {
            run.CancelPending = false;
            if (ReferenceEquals(_run, run)) UpdateControls();
        }
    }

    private void CancelFailed(ToolRun run, string message)
    {
        run.IsStopping = false;
        run.CancelError = "停止请求失败，任务可能仍在运行：" + message;
        RefreshReport();
        UpdateControls();
    }

    private void Receive(JsonObject message)
    {
        if (message["data"] is not JsonObject data)
            return;
        var name = Field(message, "event");
        if (name == "state")
        {
            ApplyState(data);
            return;
        }

        // Workflow recovery reads contribute to the same snapshot, without taking
        // ownership of the workflow run or changing the independent task's status.
        if (name == "result" && TaskReference(data) == PlayerRefreshRef &&
            (Field(data, "workflow_id").Length > 0 || (_run is null && _hostWorkflowActive)) &&
            FinalData(data) is { } result && result["player_data"] is JsonObject refresh)
        {
            ApplyPlayerSnapshot(refresh, merge: true);
            if (RunnerStatus(data) == "success" && Bool(result["success"]) != false)
                InvalidateTradePreview("账号数据已更新");
            return;
        }

        if (_run is not { } run || name == "log" && run.PageId != Affix || !OwnsEvent(run, name, data))
            return;

        if (name == "progress")
        {
            SetRunIdentity(run, data);
            var phase = Field(data, "phase");
            if (phase is "started" or "dispatched" || run.Cid.Length > 0)
                run.CanCancel = true;
            if (phase == "cancel_requested" || Bool(data["stopping"]) == true)
                run.IsStopping = true;
            ApplyToolProgress(run, data);
            RefreshReport();
            UpdateControls();
        }
        else if (name == "failure" && Field(data, "stage") == "cancel_task")
        {
            CancelFailed(run, FailureReason(data));
        }
        else if (name == "result" || name == "failure" &&
            Field(data, "stage") is ("" or "run_task" or "run_pc_task" or "run_pc_trade" or "preview_pc_trade" or "run_pc_battle"))
        {
            SetRunIdentity(run, data);
            try
            {
                SetTerminalReport(run, CompleteTool(run, data, failureEvent: name == "failure"));
            }
            catch (Exception error)
            {
                SetTerminalReport(run, new Report("failed", "读取任务结果失败", error.Message));
            }
            _run = null;
            RefreshReport();
            UpdateControls();
        }
        else if (name == "log" && run.PageId == Affix)
            AppendAffixHostLog(run, data);
    }

    private void ApplyState(JsonObject state)
    {
        var includeRuntime = !_runtimeHostStateSeen || !state.ContainsKey("root_path");
        _runtimeHostStateSeen = true;
        // Retain only the flags this view uses. Full snapshots can also contain
        // large workflow results which belong to other views.
        if (includeRuntime)
        {
            if (state.TryGetPropertyValue("busy", out var busy)) _hostBusy = Bool(busy) == true;
            if (state.TryGetPropertyValue("workflow_active", out var workflow)) _hostWorkflowActive = Bool(workflow) == true;
            if (state.TryGetPropertyValue("shutting_down", out var closing)) _hostShuttingDown = Bool(closing) == true;
        }
        if (state.TryGetPropertyValue("tasks", out var tasks))
            DeveloperAvailable = HasDeveloperTools(tasks);

        if (includeRuntime && _run is { } run && OwnsEvent(run, "state", state))
        {
            run.HostAccepted = true;
            SetRunIdentity(run, state);
            if (Bool(state["busy"]) == true)
                run.CanCancel = true;
            if (Bool(state["stopping"]) == true)
                run.IsStopping = true;
            if (run.PageId == BsTower && run.Cid.Length > 0 && Bool(state["stop_after_round"]) == true)
                run.AcceptRoundStop();
            RefreshReport();
        }
        UpdateControls();
    }

    private static string TaskReference(JsonObject data) => First(
        Field(data, "task_ref"), Field(data["gui_item"], "task_ref"),
        Field(data["payload"], "task_ref"), Field(Get(data["payload"], "gui_item"), "task_ref"),
        Field(data["run"], "task_ref"), Field(Get(data["run"], "summary"), "task_ref"));

    internal static JsonObject FinalData(JsonObject data)
    {
        if (data["business"] is JsonObject business)
            return business;
        JsonObject current = data;
        for (var depth = 0; depth < 8; depth++)
        {
            if (current["user_data"] is JsonObject userData)
                return userData;
            var nested = current["final_result"] as JsonObject ?? Get(current["run"], "detail") as JsonObject
                ?? current["detail"] as JsonObject ?? current["result"] as JsonObject ?? current["payload"] as JsonObject;
            if (nested is null)
                break;
            current = nested;
        }
        return current;
    }

    private static string RunnerStatus(JsonObject data) => First(
        Field(data, "status"), Field(data["summary"], "status"),
        Field(Get(data["run"], "summary"), "status"), Field(data["payload"], "status"),
        Field(Get(data["payload"], "summary"), "status")).ToLowerInvariant();

    private static string FailureReason(JsonObject data) => First(
        Field(data, "failure_text"), Field(data, "failure_detail"), Field(data["failure"], "text"),
        Field(data, "message"), Field(data, "error"), Field(data, "reason"),
        Field(data["payload"], "failure_text"), Field(data["payload"], "error"));

    private void QueueConfig(string key, Func<JsonObject> collect, bool clearsInvalidDraft = true)
    {
        if (!_initialized || _buildingPage)
            return;
        try
        {
            _pendingConfig[key] = collect();
            if (clearsInvalidDraft) _invalidConfigDrafts.Remove(key);
            _configTimer.Stop();
            _configTimer.Start();
        }
        catch (InvalidOperationException)
        {
            // Keep the last valid configuration while a numeric field is being edited.
            _invalidConfigDrafts.Add(key);
        }
    }

    private async Task SavePendingConfigAsync()
    {
        _configTimer.Stop();
        try { await FlushConfigAsync(); }
        catch (Exception error) { SetNotice("保存工具设置失败：" + error.Message, error: true); }
    }

    private async Task FlushConfigAsync()
    {
        await _configSave.WaitAsync();
        try
        {
            if (_pendingConfig.Count == 0)
                return;
            var patch = (JsonObject)_pendingConfig.DeepClone();
            _pendingConfig.Clear();
            try
            {
                await _session.CallAsync("save_config", new { section = "tools", value = patch });
                if (LoadError.Text.StartsWith("保存工具设置失败", StringComparison.Ordinal))
                    SetNotice("");
            }
            catch
            {
                foreach (var (key, value) in patch)
                    if (!_pendingConfig.ContainsKey(key))
                        _pendingConfig[key] = value?.DeepClone();
                throw;
            }
        }
        finally { _configSave.Release(); }
    }

    private void SetNotice(string text, bool error = false)
    {
        NoticeArea.Visibility = text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        LoadError.SetResourceReference(TextBlock.ForegroundProperty, error ? "ErrorBrush" : "CaptionBrush");
        AutomationProperties.SetLiveSetting(LoadError, error ? AutomationLiveSetting.Assertive : AutomationLiveSetting.Polite);
        LiveText(LoadError, text);
    }

    private void ToggleReport(bool animate)
    {
        if (!_pages.TryGetValue(_selected, out var page) || page.CurrentReport is null)
            return;
        if (ShowingWitchesRunReport)
            OpenTool(Witches, animate: false);
        else
        {
            if (!page.OpenReports.Remove(page.Action.Mode))
                page.OpenReports.Add(page.Action.Mode);
            RefreshReport();
            RefreshActions();
        }
        if (animate)
            SurfaceMotion.Reveal(_showingReport ? ReportView : EditorHost, backwards: !_showingReport);
    }

    private void RefreshReport()
    {
        if (!_pages.TryGetValue(_selected, out var page))
        {
            ClearDetailContent();
            return;
        }

        var report = page.CurrentReport;
        var showSnapshot = _selected == Player && page.Action.Mode == "cache";
        var showReport = showSnapshot || (report is not null && page.OpenReports.Contains(page.Action.Mode));
        var viewChanged = !ReferenceEquals(page, _displayedPage) || page.Mode != _displayedMode || showReport != _showingReport;
        _displayedPage = page;
        _displayedMode = page.Mode;
        _showingReport = showReport;

        var result = showReport ? page.ResultContent?.Invoke(page.Mode) : null;
        if (!ReferenceEquals(ResultHost.Content, result))
            ResultHost.Content = result;
        if (!ReferenceEquals(EditorHost.Content, page.Editor))
            EditorHost.Content = page.Editor;
        EditorHost.Visibility = showReport ? Visibility.Collapsed : Visibility.Visible;
        ReportView.Visibility = showReport ? Visibility.Visible : Visibility.Collapsed;
        ReportSummary.Visibility = report is null ? Visibility.Collapsed : Visibility.Visible;
        ReportToggle.Visibility = report is null || showSnapshot || (ShowingWitchesRunReport && _run?.PageId == Witches)
            ? Visibility.Collapsed : Visibility.Visible;
        ReportToggle.Content = ShowingWitchesRunReport ? "返回只读查看" : showReport ? (_selected == Recruit ? "返回统计" : "返回设置")
            : report?.State == "running" ? "查看进度" : "查看结果";
        DetailCommands.Visibility = report is not null || page.Modes.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        RefreshFooter();
        if (!showReport)
            return;

        var previous = _renderedReport;
        var startingAgain = report?.State == "running" && previous?.State != "running";
        if (viewChanged || startingAgain)
            ReportView.ScrollToTop();
        if (report is null)
        {
            _renderedReport = null;
            ReportDetails.Children.Clear();
            return;
        }

        var run = _run is { } active && active.PageId == _selected && ReferenceEquals(active.Action, page.Action) ? active : null;
        var cancelFailed = run is not null && run.CancelError.Length > 0;
        var state = cancelFailed ? "停止请求失败" : run?.IsStopping == true ? "正在停止"
            : run?.CanCancel == false ? "正在启动" : StateLabel(report.State);
        ReportState.SetResourceReference(TextBlock.ForegroundProperty,
            cancelFailed ? "ErrorBrush" : run?.IsStopping == true ? "WarningBrush" : StateBrush(report.State));
        LiveText(ReportState, state);
        var headline = run?.IsStopping == true ? "等待执行端确认停止。"
            : run?.CanCancel == false ? "正在准备任务。" : report.Headline;
        LiveText(ReportHeadline, headline);
        var reason = string.Join(Environment.NewLine, new[] { run?.CancelError, run?.RoundStopNotice, report.Reason }
            .Where(value => !string.IsNullOrWhiteSpace(value)));
        ReportReason.Visibility = reason.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        var reasonBrush = run?.CancelError.Length > 0 || report.State == "failed" ? "ErrorBrush"
            : report.State != "success" || reason.Contains("警告：", StringComparison.Ordinal) ? "WarningBrush" : "ForegroundBrush";
        ReportReason.SetResourceReference(TextBlock.ForegroundProperty, reasonBrush);
        LiveText(ReportReason, reason);

        if (!viewChanged && ReferenceEquals(report, previous))
            return;
        _renderedReport = report;
        if (result is DiveSceneView diveView)
            diveView.Present(report.Dive, _session.RootPath);
        if (result is WitchesSceneView parade)
            parade.Present(report.Parade, report.State);
        var recovery = RecoveryText(_selected, page.Action, report);
        RecoveryHint.Text = recovery;
        RecoveryHint.Visibility = recovery.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        ReportDetails.Children.Clear();
        if (report.Facts is { } facts && facts.Any(row => !string.IsNullOrWhiteSpace(row.Value)))
            ReportDetails.Children.Add(Group("", ResultRows(facts)));
        if (report.Groups is not null)
        {
            foreach (var group in report.Groups.Where(group => group.Rows.Count > 0))
                ReportDetails.Children.Add(Group(group.Name, ResultRows(group.Rows)));
        }

        if (report.Meter is { Total: > 0 } value && double.IsFinite(value.Done) && double.IsFinite(value.Total))
        {
            MeterText.Visibility = ReportMeter.Visibility = Visibility.Visible;
            ReportMeter.Maximum = value.Total;
            var target = Math.Clamp(value.Done, 0, value.Total);
            var continuing = !viewChanged && !startingAgain && previous?.Meter is { } old &&
                old.Label == value.Label && old.Unit == value.Unit && old.Total == value.Total;
            MeterText.Text = value.Unit == "%" && value.Total == 100
                ? $"{value.Label} {value.Done:0.#}%"
                : $"{value.Label} {value.Done:0.#} / {value.Total:0.#} {value.Unit}".TrimEnd();
            AutomationProperties.SetName(ReportMeter, MeterText.Text);
            if (!continuing)
                ReportMeter.Value = target;
            SurfaceMotion.Progress(ReportMeter, target);
        }
        else
            MeterText.Visibility = ReportMeter.Visibility = Visibility.Collapsed;

        if (!viewChanged && previous?.State == "running" && report.State != "running")
            SurfaceMotion.Reveal(ReportSummary);
    }

    private static string RecoveryText(string id, ToolAction action, Report report)
    {
        if (report.AwaitingGameConfirmation)
            return "候选已保留在游戏界面。请手动选择旧词缀并确认替换。";
        if (report.State is not ("failed" or "cancelled" or "blocked" or "stopped" or "stale" or "no_plan"))
            return "";

        return id switch
        {
            Affix => "核对游戏中保留的候选，并确认词缀替换窗口仍然打开。",
            Rewards => "请先在游戏中核对领取结果。回到站场主界面后，可重试当前领取方式。",
            Dive when action.Mode == "loop" => "确认游戏处于识海深潜活动首页后重试。",
            Dive => "确认当前仍在要接手的识海关卡，再重试。",
            Scuffle => "确认游戏处于无垠乱斗活动首页后重试。",
            Witches when action.Mode == "run" => "保留游戏当前页面，切换到「只读查看」核对许可和对局进度后再决定是否继续。",
            Witches => "请检查桥接输入器是否开启，并确认游戏处于书林迷津活动页或局内。",
            BsTower => "再次启动时会接续未完成的对局。请确认桥接输入器已开启，游戏停在冬之塔活动首页或塔内对局中。",
            Calculation => "确认游戏处于虚演刻录关卡选择页后重试。",
            Trade when report.State is "no_plan" or "stale" => "返回设置检查城市和预算，再试算。",
            _ => ""
        };
    }

    private static Grid ResultRows(IEnumerable<(string Label, string Value)> values)
    {
        var grid = new Grid();
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(2, GridUnitType.Star), MaxWidth = 180 });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(5, GridUnitType.Star) });
        foreach (var (label, value) in values.Where(pair => !string.IsNullOrWhiteSpace(pair.Value)))
        {
            var row = grid.RowDefinitions.Count;
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            var text = Text(value);
            text.Margin = new Thickness(0, 3, 0, 3);
            Grid.SetRow(text, row);
            if (label.Length > 0)
            {
                var term = Caption(label);
                term.Margin = new Thickness(0, 4, 10, 3);
                Grid.SetRow(term, row);
                grid.Children.Add(term);
                Grid.SetColumn(text, 1);
            }
            else
                Grid.SetColumnSpan(text, 2);
            grid.Children.Add(text);
        }
        return grid;
    }

    private static string StateLabel(string state) => state switch
    {
        "running" => "运行中", "success" => "已完成", "failed" => "失败", "cancelled" => "已取消",
        "stopped" => "已停止", "blocked" => "无法继续", "no_plan" => "无可执行路线", "stale" => "方案已失效",
        _ => "待运行"
    };

    private static string StateBrush(string state) => state switch
    {
        "success" => "SuccessBrush", "failed" => "ErrorBrush", "running" => "AccentBrush",
        "blocked" or "no_plan" or "stale" or "cancelled" or "stopped" => "WarningBrush", _ => "CaptionBrush"
    };

    private static string Translate(string raw, IReadOnlyDictionary<string, string> labels) => labels.GetValueOrDefault(raw, raw);
}
