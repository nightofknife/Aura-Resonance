using System.Globalization;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;

namespace Aura.Wpf;

public partial class HistoryView : UserControl
{
    private readonly DesktopSession _session;
    private IReadOnlyList<HistoryRow> _rows = [];
    private JsonArray? _sourceRows;
    private JsonArray? _taskCatalog;
    private Dictionary<string, string> _taskTitles = new(StringComparer.OrdinalIgnoreCase);
    private JsonObject? _latestResult;
    private HistoryRow? _selectedRow;
    private HistoryRow? _detailRow;
    private bool _refreshing;
    private bool _refreshAgain;
    private bool _replacingRows;
    private bool _showingLatest;
    private bool _stacked;

    public HistoryView(DesktopSession session)
    {
        _session = session;
        InitializeComponent();
        Filter.SelectedIndex = 0;
        Sort.SelectedIndex = 0;
        Filter.SelectionChanged += FilterChanged;
        Sort.SelectionChanged += FilterChanged;
        HistorySearch.TextChanged += (_, _) =>
        {
            ClearHistorySearch.Visibility = HistorySearch.Text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
            ApplyFilter();
        };
        Runs.SelectionChanged += RunChanged;
        _session.Subscribe(Receive, "state", "history", "result", "failure");
    }

    internal async Task RefreshAsync()
    {
        if (_refreshing || _session.IsShuttingDown)
            return;
        _refreshing = true;
        RefreshButton.IsEnabled = false;
        UpdateListStatus();
        try
        {
            SetRows(await _session.CallAsync("history"));
            Announce(HistoryNotice, "");
        }
        catch (Exception error)
        {
            Announce(HistoryNotice, $"读取运行历史失败：{error.Message}", "ErrorBrush");
            if (!_session.IsShuttingDown)
                _session.ReportError("读取运行历史失败", error);
        }
        finally
        {
            _refreshing = false;
            RefreshButton.IsEnabled = true;
            UpdateListStatus();
            if (_refreshAgain)
            {
                _refreshAgain = false;
                if (IsVisible) _ = RefreshAsync();
            }
        }
    }

    private async void RefreshClicked(object sender, RoutedEventArgs e) => await RefreshAsync();

    private void Receive(JsonObject message)
    {
        if (message["data"] is not JsonObject data)
            return;

        var type = ShellJson.Text(message, "event");
        if (type == "state")
        {
            UpdateTaskCatalog(data["tasks"] as JsonArray);
            return;
        }
        if (type == "history")
        {
            SetRows(data);
            return;
        }
        if (_session.IsShuttingDown || type is not ("result" or "failure"))
            return;
        var stage = ShellJson.Text(data, "stage");
        if (type == "failure" && ((stage is "list_runs" or "list_tasks") ||
            (stage == "poll_run" && ShellJson.Flag(data, "recoverable"))))
            return;

        _latestResult = data;
        LatestButton.Visibility = Visibility.Visible;
        if (_showingLatest)
            ShowResult(HistoryRow.From(data, _taskTitles));
        if (IsVisible && _session.LastState.ContainsKey("runtime_preparing"))
        {
            if (_refreshing) _refreshAgain = true;
            else _ = RefreshAsync();
        }
    }

    private void UpdateTaskCatalog(JsonArray? tasks)
    {
        if (tasks is null || JsonNode.DeepEquals(_taskCatalog, tasks))
            return;
        _taskCatalog = tasks;
        var titles = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var task in tasks.OfType<JsonObject>())
        {
            var reference = ShellJson.Text(task, "task_ref");
            var title = ShellJson.Text(task, "title");
            if (reference.Length > 0 && IsDisplayTitle(title) && !title.Equals(TaskKey(reference), StringComparison.OrdinalIgnoreCase))
                titles[reference] = title;
        }
        // Old rows may only carry a task name. Use it when the catalog maps it unambiguously.
        foreach (var group in titles.ToArray().GroupBy(pair => TaskKey(pair.Key), StringComparer.OrdinalIgnoreCase))
        {
            if (group.Count() == 1)
                titles.TryAdd(group.Key, group.First().Value);
        }
        _taskTitles = titles;
        if (_sourceRows is not null)
            RebuildRows();
        if (_showingLatest && _latestResult is not null)
            ShowResult(HistoryRow.From(_latestResult, _taskTitles));
    }

    private void SetRows(JsonObject data)
    {
        if (data["rows"] is not JsonArray rows)
            throw new DesktopProtocolException("后台未返回运行历史记录。");
        if (JsonNode.DeepEquals(_sourceRows, rows))
            return;
        _sourceRows = rows;
        RebuildRows();
    }

    private void RebuildRows()
    {
        _rows = _sourceRows!.OfType<JsonObject>().Select(row => HistoryRow.From(row, _taskTitles)).ToList();
        ApplyFilter();
    }

    private void FilterChanged(object sender, SelectionChangedEventArgs e)
    {
        if (ReferenceEquals(sender, e.Source))
            ApplyFilter();
    }

    private void ApplyFilter()
    {
        var filter = (Filter.SelectedItem as ComboBoxItem)?.Tag as string ?? "all";
        var tokens = HistorySearch.Text.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        var matching = _rows.Where(row => (filter == "all" || row.Kind == filter) && row.Matches(tokens));
        var ordered = matching.OrderBy(row => !row.StartTime.HasValue);
        var rows = (Sort.SelectedIndex == 1
            ? ordered.ThenBy(row => row.StartTime)
            : ordered.ThenByDescending(row => row.StartTime)).ToList();

        var hadFocus = Runs.IsKeyboardFocusWithin;
        var wanted = _selectedRow;
        var selection = _showingLatest || wanted is null ? null : rows.FirstOrDefault(row => row.SameRun(wanted));
        _replacingRows = true;
        try
        {
            Runs.ItemsSource = rows;
            Runs.SelectedItem = selection;
        }
        finally
        {
            _replacingRows = false;
        }

        if (selection is not null)
        {
            _selectedRow = selection;
            Runs.ScrollIntoView(selection);
            if (hadFocus)
            {
                Runs.Focus();
                Dispatcher.BeginInvoke(DispatcherPriority.Input, new Action(() =>
                {
                    if (Runs.IsKeyboardFocusWithin && ReferenceEquals(Runs.SelectedItem, selection))
                        (Runs.ItemContainerGenerator.ContainerFromItem(selection) as ListBoxItem)?.Focus();
                }));
            }
        }
        if (!_showingLatest)
            ShowResult(selection);
        UpdateListStatus();
    }

    private void ClearSearchClicked(object sender, RoutedEventArgs e)
    {
        HistorySearch.Focus();
        HistorySearch.Clear();
    }

    private void HistoryKeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.F && Keyboard.Modifiers == ModifierKeys.Control)
        {
            HistorySearch.Focus();
            HistorySearch.SelectAll();
            e.Handled = true;
        }
        else if (HistorySearch.IsKeyboardFocused && e.Key == Key.Escape && HistorySearch.Text.Length > 0)
        {
            HistorySearch.Clear();
            e.Handled = true;
        }
        else if (HistorySearch.IsKeyboardFocused && (e.Key is Key.Enter or Key.Down) && Runs.Items.Count > 0)
        {
            var row = Runs.SelectedItem ?? Runs.Items[0];
            Runs.SelectedItem = row;
            Runs.ScrollIntoView(row);
            Runs.UpdateLayout();
            if (Runs.ItemContainerGenerator.ContainerFromItem(row) is ListBoxItem item)
                item.Focus();
            else
                Runs.Focus();
            e.Handled = true;
        }
    }

    private void UpdateListStatus()
    {
        int count = Runs.Items.Count;
        RowCount.Text = _refreshing ? "正在刷新…" : _sourceRows is null ? "" : $"{count} 条记录";
        ListHint.Visibility = count == 0 ? Visibility.Visible : Visibility.Collapsed;
        if (count == 0)
        {
            ListHint.Text = _refreshing ? "正在读取运行记录…" : _sourceRows is null
                ? "暂无可显示的记录。"
                : _rows.Count == 0 ? "暂无运行记录。" : "没有符合当前筛选条件的记录。";
        }
    }

    private void RunChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_replacingRows || !ReferenceEquals(sender, e.Source))
            return;
        _showingLatest = false;
        _selectedRow = Runs.SelectedItem as HistoryRow;
        ShowResult(_selectedRow, reveal: PointerNavigation);
    }

    private void OpenLatest(object sender, RoutedEventArgs e)
    {
        if (_latestResult is null)
            return;
        _replacingRows = true;
        Runs.SelectedItem = null;
        _replacingRows = false;
        _showingLatest = true;
        ShowResult(HistoryRow.From(_latestResult, _taskTitles), reveal: PointerNavigation);
    }

    private static bool PointerNavigation => InputManager.Current.MostRecentInputDevice is MouseDevice or TouchDevice or StylusDevice;

    private void ShowResult(HistoryRow? row, bool reveal = false)
    {
        var previous = _detailRow;
        bool sameRun = row is not null && row.SameRun(previous);
        _detailRow = row;
        SelectedDetail.DataContext = row;
        DetailScroll.Visibility = row is null ? Visibility.Collapsed : Visibility.Visible;
        DetailHint.Visibility = row is null ? Visibility.Visible : Visibility.Collapsed;
        DetailHint.Text = Runs.Items.Count == 0 ? "暂无记录可查看。" : "选择一条记录查看结果。";
        if (!sameRun)
        {
            TechnicalDetails.IsExpanded = false;
            DetailScroll.ScrollToHome();
            Announce(CopyNotice, "");
        }
        if (row is null)
            return;

        DetailTitle.Text = row.Summary;
        DetailTitle.ToolTip = DetailTitle.Text;
        DetailMetadata.Text = row.Duration == "--" ? row.TimestampLabel : $"{row.TimestampLabel}  ·  用时 {row.Duration}";
        DetailMetadata.ToolTip = DetailMetadata.Text;
        DetailSummary.Text = row.Payload.ContainsKey("prison_summary")
            ? ShellJson.First(ShellJson.Text(row.Payload, "result_text"), row.Subtitle) : row.Subtitle;
        DetailSummary.Visibility = DetailSummary.Text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        DetailsButton.Visibility = FailureText(row.Payload).Length > 0 || row.Tone == "Error" ? Visibility.Visible : Visibility.Collapsed;
        if (TechnicalDetails.IsExpanded && !JsonNode.DeepEquals(previous?.Payload, row.Payload))
            ShowTechnicalDetails(row);
        if (reveal && !sameRun)
            SurfaceMotion.Reveal(SelectedDetail);
    }

    private void TechnicalExpanded(object sender, RoutedEventArgs e)
    {
        if (_detailRow is not { } row)
            return;
        ShowTechnicalDetails(row);
        bool reveal = PointerNavigation;
        Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
        {
            if (!TechnicalDetails.IsExpanded || !row.SameRun(_detailRow))
                return;
            var firstLine = TechnicalIdentity.IsVisible ? TechnicalIdentity : DetailText;
            firstLine.BringIntoView(new Rect(0, 0, 1, 28));
            if (reveal)
                SurfaceMotion.Reveal(TechnicalContent);
        }));
    }

    private void TechnicalCollapsed(object sender, RoutedEventArgs e)
    {
        TechnicalIdentity.Clear();
        DetailText.Clear();
    }

    private void ShowTechnicalDetails(HistoryRow row)
    {
        (string Label, string Value)[] fields =
        [
            ("CID", row.Cid), ("任务引用", row.TaskReference), ("任务名", row.TaskName), ("任务 ID", row.TaskId),
            ("原始状态", row.RawStatus)
        ];
        TechnicalIdentity.Text = string.Join(Environment.NewLine, fields.Where(field => field.Value.Length > 0)
            .DistinctBy(field => field.Value).Select(field => $"{field.Label}  {field.Value}"));
        TechnicalIdentity.Visibility = TechnicalIdentity.Text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        var result = CompleteResult(row.Payload);
        if (DetailText.Text == result)
            return;
        DetailText.Text = result;
        DetailText.ScrollToHome();
    }

    private static string CompleteResult(JsonObject payload)
    {
        var result = ShellJson.Text(payload, "result_text");
        if (payload.ContainsKey("prison_summary") && result.Length > 0) return result;
        return result.Length == 0 || result == FailureText(payload) ? Render(payload) : result;
    }

    private void CopyResult(object sender, RoutedEventArgs e)
    {
        if (_detailRow is not { } row)
            return;
        try
        {
            var failure = FailureText(row.Payload);
            var result = CompleteResult(row.Payload);
            Clipboard.SetText(failure.Length > 0 && failure != result ? $"{failure}{Environment.NewLine}{Environment.NewLine}{result}" : result);
            Announce(CopyNotice, "已复制", "SuccessBrush");
            if (PointerNavigation)
                SurfaceMotion.Reveal(CopyNotice);
        }
        catch (ExternalException)
        {
            Announce(CopyNotice, "复制失败，请重试。", "ErrorBrush");
        }
    }

    private void ShowDetails(object sender, RoutedEventArgs e)
    {
        if (_detailRow?.Payload is { } payload)
        {
            var summary = ShellJson.First(FailureText(payload), DetailTitle.Text);
            HistoryDiagnostics.Show(Window.GetWindow(this), _session, summary, payload);
        }
    }

    private void PanesSizeChanged(object sender, SizeChangedEventArgs e)
    {
        bool stacked = e.NewSize.Width < 505;
        if (stacked == _stacked)
            return;

        _stacked = stacked;
        ListColumn.Width = new GridLength(stacked ? 1 : 2, GridUnitType.Star);
        ColumnGap.Width = stacked ? new GridLength(0) : new GridLength(12);
        DetailColumn.Width = stacked ? new GridLength(0) : new GridLength(3, GridUnitType.Star);
        ListRow.Height = new GridLength(stacked ? 2 : 1, GridUnitType.Star);
        RowGap.Height = stacked ? new GridLength(8) : new GridLength(0);
        DetailRow.Height = stacked ? new GridLength(3, GridUnitType.Star) : new GridLength(0);
        Grid.SetColumn(DetailPane, stacked ? 0 : 2);
        Grid.SetRow(DetailPane, stacked ? 2 : 0);
    }

    private static void Announce(TextBlock block, string text, string brush = "CaptionBrush")
    {
        block.SetResourceReference(TextBlock.ForegroundProperty, brush);
        block.Visibility = text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        if (block.Text == text)
            return;
        block.Text = text;
        if (block.IsVisible && AutomationPeer.ListenerExists(AutomationEvents.LiveRegionChanged))
            UIElementAutomationPeer.CreatePeerForElement(block)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    private static string StatusLabel(string status) => status switch
    {
        "queued" or "pending" => "排队中", "running" => "运行中", "stopping" => "正在停止", "success" => "成功",
        "failed" => "失败", "error" => "错误", "timeout" or "timed_out" => "超时", "blocked" => "受阻", "partial" => "部分完成",
        "canceled" or "cancelled" => "已取消", "stopped" => "已停止", _ => "未知"
    };

    private static string StatusTone(string status) => status switch
    {
        "queued" or "pending" or "running" or "stopping" => "Active", "success" => "Success",
        "failed" or "error" or "timeout" or "timed_out" or "blocked" => "Error",
        "canceled" or "cancelled" or "stopped" or "partial" => "Warning", _ => ""
    };

    internal static string FailureText(JsonObject payload) => ShellJson.First(
        ShellJson.Text(payload, "failure_text"), ShellJson.Text(payload["failure"] as JsonObject, "text"),
        ShellJson.Text(payload, "failure_detail"),
        string.IsNullOrWhiteSpace(ShellJson.Text(payload, "stage")) ? "" : ShellJson.Text(payload, "error"));

    internal static string RunId(JsonObject payload) => ShellJson.First(
        ShellJson.Text(payload, "cid"), ShellJson.Text(payload, "run_id"), ShellJson.Text(payload, "id"),
        ShellJson.Text(payload["dispatch"] as JsonObject, "cid"), ShellJson.Text(payload["summary"] as JsonObject, "cid"),
        ShellJson.Text(RunSummary(payload), "cid"));

    private static JsonObject? RunSummary(JsonObject payload) =>
        (payload["run"] as JsonObject)?["summary"] as JsonObject ?? payload["summary"] as JsonObject;

    private static string RunStatus(JsonObject payload)
    {
        var summary = RunSummary(payload);
        return ShellJson.First(ShellJson.Text(payload, "status"), ShellJson.Text(payload, "state"),
            ShellJson.Text(summary, "status"), ShellJson.Text(summary, "state")).ToLowerInvariant();
    }

    private static JsonNode? RawFinalResult(JsonObject payload)
    {
        var detail = (payload["run"] as JsonObject)?["detail"] as JsonObject ?? payload["detail"] as JsonObject;
        if (detail?["final_result"] is JsonNode nested)
            return nested;
        if (payload["final_result"] is JsonNode final)
            return final;
        var serialized = ShellJson.Text(payload, "final_result_json");
        if (serialized.Length == 0)
            return null;
        try { return JsonNode.Parse(serialized); }
        catch (JsonException) { return new JsonObject { ["raw"] = serialized }; }
    }

    private static JsonObject FinalResult(JsonObject payload)
    {
        JsonObject result = RawFinalResult(payload) as JsonObject ?? payload;
        for (var index = 0; index < 6; index++)
        {
            if (result["user_data"] is JsonObject userData)
                return userData;
            var next = result["final_result"] as JsonObject ??
                       (result["run"] as JsonObject)?["detail"] as JsonObject ??
                       result["detail"] as JsonObject;
            if (next is null)
                break;
            result = next;
        }
        return result;
    }

    private static string Render(JsonObject payload)
    {
        var cid = RunId(payload);
        var status = RunStatus(payload);
        var fields = new[] { cid.Length > 0 ? $"CID {cid}" : "", status.Length > 0 ? StatusLabel(status) : "" };
        var heading = string.Join(Environment.NewLine, fields.Where(field => field.Length > 0));
        var rendered = (RawFinalResult(payload) ?? payload).ToJsonString(ShellJson.DisplayOptions);
        return heading.Length > 0 ? $"{heading}\n\n{rendered}" : rendered;
    }

    private static string FormatDuration(string raw)
    {
        if (!double.TryParse(raw, NumberStyles.Float, CultureInfo.InvariantCulture, out var milliseconds)
            || !double.IsFinite(milliseconds) || milliseconds < 0 || milliseconds > TimeSpan.MaxValue.TotalMilliseconds)
        {
            return "--";
        }
        var seconds = (long)(milliseconds / 1000);
        return $"{seconds / 3600:00}:{seconds / 60 % 60:00}:{seconds % 60:00}";
    }

    private static DateTimeOffset? ParseStartTime(string value)
    {
        // The run store and live summaries both report Unix milliseconds.
        if (long.TryParse(value, NumberStyles.Integer, CultureInfo.InvariantCulture, out var milliseconds))
            return milliseconds is > 0 and <= 253_402_300_799_999L
                ? DateTimeOffset.FromUnixTimeMilliseconds(milliseconds) : null;
        return DateTimeOffset.TryParse(value, CultureInfo.InvariantCulture, DateTimeStyles.AssumeLocal, out var timestamp)
            ? timestamp : null;
    }

    private static string TaskKey(string value) => value[(value.LastIndexOf(':') + 1)..];

    private static bool IsDisplayTitle(string value) => value.Any(character => character is >= '\u3400' and <= '\u9fff')
        || (value.Any(char.IsLetter) && !value.Contains('_') && !value.Contains('/') && !value.Contains('\\')
            && !value.StartsWith("tasks:", StringComparison.OrdinalIgnoreCase));

    private static string KnownTaskTitle(string key) => key.ToLowerInvariant() switch
    {
        "enter_main" => "进入主界面",
        "close_game" => "关闭游戏",
        "player_data_refresh" => "货运前数据刷新",
        "player_data_get_latest" => "读取用户数据缓存",
        "trade_start_preflight_pc" => "货运起始检查",
        "auto_cycle_trade_pc" => "自动跑商",
        "preview_trade_plan_pc" => "跑商试算",
        "auto_battle_dispatch_pc" => "自动战斗",
        "auto_prison_management_pc" => "整顿中心自动经营",
        "run_prison_management_pc" => "整顿中心经营",
        "collect_rewards_pc" => "领取奖励",
        "collect_daily_mission_rewards_pc" => "领取每日任务奖励",
        "collect_battle_pass_rewards_pc" => "领取通行证奖励",
        "affix_refresh_pc" => "刷新装备词缀",
        "affix_refresh_read_pc" => "读取装备词缀",
        "calculation_recording_pc" => "虚演刻录",
        "witches_pc" => "书林迷津",
        "bstower_pc" => "冬之塔",
        "eternal_scuffle_pc" => "无垠乱斗",
        "consciousness_deep_dive_plan_pc" => "识海深潜移动规划",
        "consciousness_deep_dive_scan_pc" or "consciousness_deep_dive_read_board_pc" => "读取识海深潜布局",
        "consciousness_deep_dive_planned_run_pc" => "识海深潜关卡自动运行",
        "consciousness_deep_dive_loop_pc" => "识海深潜循环",
        "team_recommendation_pc" => "配队推荐",
        "recruit_passengers_by_flyer" => "传单揽客",
        "read_train_carriage_counts_pc" => "读取车厢数量",
        "replace_train_carriage_pc" => "更换车厢",
        _ => ""
    };

    private sealed record HistoryRow(string Cid, string Status, string RawStatus, string Kind, string KindLabel, string Summary, string Subtitle,
        string StartedAt, DateTimeOffset? StartTime, string Duration, string TaskName, string TaskReference, string TaskId, JsonObject Payload)
    {
        private bool TowerBlocked { get; init; }
        public string StatusLabel => TowerBlocked ? "无法继续" : HistoryView.StatusLabel(Status);
        public string Tone => TowerBlocked ? "Warning" : StatusTone(Status);
        public string StatusIcon => Tone switch
        {
            "Success" => "\uE73E",
            "Error" => "\uE783",
            "Warning" => "\uE7BA",
            "Active" => "\uE823",
            _ => "\uE946"
        };
        public string TimestampLabel => StartTime?.ToLocalTime().ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture)
            ?? ShellJson.First(StartedAt, "开始时间未知");
        public string ListSubtitle => Subtitle.Split('\n', 2)[0].TrimEnd('\r');
        public string AccessibleName => string.Join("，", new[] { Summary, StatusLabel, TimestampLabel, ListSubtitle }
            .Where(part => part.Length > 0));

        internal bool SameRun(HistoryRow? other) => other is not null && (Cid.Length > 0
            ? string.Equals(Cid, other.Cid, StringComparison.Ordinal)
            : JsonNode.DeepEquals(Payload, other.Payload));

        internal bool Matches(string[] tokens)
        {
            if (tokens.Length == 0)
                return true;
            string[] searchable = [Summary, KindLabel, Kind, Cid, StatusLabel, Status, RawStatus, Subtitle, TimestampLabel,
                TaskReference, TaskName, TaskId];
            return tokens.All(token => searchable.Any(field => field.Contains(token, StringComparison.OrdinalIgnoreCase)));
        }

        internal static HistoryRow From(JsonObject row, IReadOnlyDictionary<string, string> titles)
        {
            var run = RunSummary(row);
            var item = row["gui_item"] as JsonObject;
            var task = ShellJson.First(ShellJson.Text(row, "task_name"), ShellJson.Text(run, "task_name"));
            var reference = ShellJson.First(ShellJson.Text(row, "task_ref"), ShellJson.Text(run, "task_ref"), ShellJson.Text(item, "task_ref"));
            var id = ShellJson.First(ShellJson.Text(row, "task_id"), ShellJson.Text(run, "task_id"));
            var identity = $"{task} {reference} {id}".ToLowerInvariant();
            var kind = ShellJson.Text(row, "history_kind");
            if (kind.Length == 0)
            {
                (string Key, string Kind)[] kinds = [("preview_trade_plan_pc", "trade_preview"), ("combined_commerce", "combined_commerce"),
                    ("passenger", "passenger"), ("battle", "battle"), ("auto_cycle_trade", "trade")];
                kind = kinds.FirstOrDefault(pair => identity.Contains(pair.Key, StringComparison.Ordinal)).Kind ?? "task";
            }
            var type = kind switch
            {
                "trade" => "跑商", "trade_preview" => "跑商试算", "battle" => "战斗", "passenger" => "客运",
                "combined_commerce" => "客货运组合", _ => "任务"
            };
            var result = FinalResult(row);
            var tower = result["bstower"] as JsonObject;
            var routeLabel = "";
            var resultText = ShellJson.First(ShellJson.Text(row, "prison_summary"), ShellJson.Text(tower, "message"), ShellJson.Text(result, "reason"));
            switch (kind)
            {
                case "passenger":
                    var route = result["passenger_route"] as JsonObject;
                    var cityA = ShellJson.Text(route?["city_a"] as JsonObject, "city_name");
                    var cityB = ShellJson.Text(route?["city_b"] as JsonObject, "city_name");
                    routeLabel = string.Join(" ↔ ", new[] { cityA, cityB }.Where(name => name.Length > 0));
                    if (result["completed_legs"] is JsonArray legs)
                        resultText = $"已完成 {legs.Count} 个单程";
                    break;
                case "trade":
                case "trade_preview":
                    var trade = row["trade_summary"] as JsonObject ?? result;
                    var cities = (trade["city_path"] as JsonArray)?.Select(ShellJson.Text) ?? [];
                    routeLabel = string.Join(" → ", cities.Where(city => city.Length > 0));
                    var profit = ShellJson.First(ShellJson.Text(trade, "actual_profit"), ShellJson.Text(trade, "actual_profit_exact"));
                    if (FreightProgress.IsEmptyReturn(trade))
                        resultText = FreightProgress.JiaoziIncome(trade);
                    else if (profit.Length > 0)
                        resultText = $"实际收益 {profit}";
                    else if (FreightProgress.IncludesPassenger(trade) && ShellJson.Text(trade, "expected_combined_profit") is { Length: > 0 } combined)
                        resultText = $"预计客货合计 {combined}";
                    else if (ShellJson.Text(trade, "expected_profit") is { Length: > 0 } previewProfit)
                        resultText = kind == "trade_preview" ? $"试算收益 {previewProfit}" : $"预计净收益 {previewProfit}";
                    if (FreightProgress.EstimateNote(trade) is { Length: > 0 } estimate)
                        resultText = string.Join(" · ", new[] { resultText, estimate }.Where(text => text.Length > 0));
                    break;
            }
            var failure = FailureText(row);
            if (failure.Length > 0)
                resultText = failure;
            var subtitle = string.Join(" · ", new[] { routeLabel, resultText }.Where(part => part.Length > 0));
            var started = ShellJson.First(ShellJson.Text(row, "started_at_ms"), ShellJson.Text(row, "started_at"),
                ShellJson.Text(row, "created_at"), ShellJson.Text(run, "started_at_ms"), ShellJson.Text(run, "started_at"));
            if (started == "0")
                started = "";
            var startTime = ParseStartTime(started);
            var rawStatus = RunStatus(row);
            var status = rawStatus;
            if (ShellJson.Text(row, "prison_state") is "cancelled")
                status = "cancelled";
            else if (ShellJson.Text(row, "prison_state") == "partial" && rawStatus == "success")
                status = "partial";
            else if (ShellJson.Text(tower, "status") == "blocked" && (rawStatus is "" or "success"))
                status = "blocked";
            else if (failure.Length > 0 && (rawStatus is "" or "success"))
            {
                var resultStatus = ShellJson.Text(result, "status").ToLowerInvariant();
                status = StatusTone(resultStatus) is "Error" or "Warning" ? resultStatus : "failed";
            }
            var failureTask = ShellJson.Text(row["failure"] as JsonObject, "task");
            var label = new[] { ShellJson.Text(item, "label"), ShellJson.Text(row, "label"), ShellJson.Text(row, "trace_label"),
                ShellJson.Text(row, "task_title"), failureTask }
                .FirstOrDefault(value => value != "任务" && IsDisplayTitle(value)) ?? "";
            var title = ShellJson.First(label, KnownTaskTitle(TaskKey(reference)), KnownTaskTitle(TaskKey(task)),
                titles.GetValueOrDefault(reference, ""), titles.GetValueOrDefault(task, ""),
                task.Any(character => character is >= '\u3400' and <= '\u9fff') ? task : "", type);
            return new(RunId(row), status, rawStatus, kind, type, title, subtitle, started, startTime,
                FormatDuration(ShellJson.First(ShellJson.Text(row, "duration_ms"), ShellJson.Text(run, "duration_ms"))),
                task, reference, id, row) { TowerBlocked = tower is not null && status == "blocked" };
        }
    }
}

