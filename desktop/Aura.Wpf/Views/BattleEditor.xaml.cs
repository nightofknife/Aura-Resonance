using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Threading;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class BattleEditor : UserControl
{
    private sealed record Route(string Id, string Category, string Subcategory, string Mission, string Label, string City, int[] Days);

    private readonly DesktopSession session;
    private readonly ComboBox category = Combo(("ct", "协同终端"), ("gp", "全域整备"));
    private readonly ComboBox subcategory = Combo(System.Array.Empty<Choice>());
    private readonly ComboBox mission = Combo(("expel", "驱逐"), ("bounty", "悬赏"));
    private readonly ComboBox route = Combo(System.Array.Empty<Choice>());
    private readonly ComboBox difficulty = Combo(("1", "I－简单"), ("2", "II－困难"), ("3", "III－艰巨"),
        ("4", "IV－激战"), ("5", "V－苦战"), ("6", "VI－鏖战"));
    private readonly ComboBox formation = Combo(("", "游戏默认队伍"), ("1", "队伍 1"), ("2", "队伍 2"), ("3", "队伍 3"), ("4", "队伍 4"));
    private readonly TextBox stage = Field("1");
    private readonly TextBox threat = Field("1");
    private readonly TextBox capture = Field("0");
    private readonly TextBox count = Field("1");
    private readonly Dictionary<string, Grid> fields = new();
    private readonly List<Route> routes = new();
    private readonly Dictionary<string, CheckBox> structuralChecks = new();
    private readonly Dictionary<string, (ListBoxItem Item, TextBlock Summary)> weekItems = new();
    private readonly Dictionary<string, double> dayOffsets = new();
    private readonly Dictionary<JsonObject, string> countDrafts = new();
    private readonly List<TextBlock> statusLabels = new();
    private readonly List<TextBox> jobCounts = new();
    private readonly Dictionary<string, string[]> jobStates = new();
    private readonly System.Threading.SemaphoreSlim saves = new(1, 1);
    private readonly Button add;
    private readonly Button jobUp;
    private readonly Button jobDown;
    private readonly Button jobCopy;
    private readonly Button jobRemove;
    private readonly Button typeUp;
    private readonly Button typeDown;
    private JsonObject days = new();
    private JsonObject savedDays = new();
    private string weekday = GameDay;
    private string details = "";
    private bool synchronizing;
    private bool ready;
    private bool editingEnabled = true;
    private bool pointerNavigation;
    private int pendingSaves;
    private Task? loadTask;

    internal bool IsReady => ready;
    internal bool IsSaving => pendingSaves > 0;
    internal bool HasUnsavedChanges { get; private set; }
    internal string OverviewSummary => TodaySummary.Text;
    internal event Action? Changed;
    private static readonly string[] DayIds = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
    private static readonly string[] DayLabels = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
    private static readonly Dictionary<string, string> Subcategories = new()
    {
        ["tie_an"] = "铁安局", ["regional_ops_center"] = "区域作战中心", ["action_summary"] = "行动汇总"
    };
    private static readonly Dictionary<string, string> Missions = new()
    {
        ["expel"] = "驱逐", ["bounty"] = "悬赏", ["regional_ops"] = "区域作战"
    };
    private static readonly Dictionary<string, string> Groups = new()
    {
        ["blade_encirclement"] = "利刃围剿", ["global_supply"] = "全境特供", ["smuggler_crackdown"] = "私贩追缴"
    };
    private static readonly Dictionary<string, string> Stages = new()
    {
        ["special_order"] = "特殊订单", ["blade_action"] = "利刃行动", ["read_by_lamp"] = "挑灯看剑",
        ["weapon_material_analysis"] = "武器材质分析", ["knight_novel"] = "骑士小说", ["i_think_i_am"] = "我思我在",
        ["what_i_know"] = "所知所闻", ["big_one"] = "大的！", ["total_encirclement"] = "总体围剿",
        ["elegant"] = "雅致", ["standard"] = "制式", ["savior"] = "救世", ["cutting_edge"] = "尖端",
        ["chaos"] = "混沌", ["magic"] = "魔力", ["blind_box"] = "盲盒"
    };
    private static readonly Dictionary<string, string> Structural = new()
    {
        ["disordered_roots"] = "乱序根须", ["hetero_branches"] = "异构厄枝",
        ["echo_buoy"] = "混响浮标", ["birch_buoy"] = "桦树浮标"
    };
    private static string GameDay => DayIds[((int)DateTimeOffset.UtcNow.AddHours(3).DayOfWeek + 6) % 7];
    private static string DayLabel(string key) => System.Array.IndexOf(DayIds, key) is var index && index >= 0 ? DayLabels[index] : key;
    private JsonObject Day => Object(days[weekday]);
    private JsonArray Jobs => (JsonArray)Day["jobs"]!;
    private JsonArray Types => (JsonArray)Day["structural_types"]!;

    public BattleEditor(DesktopSession session)
    {
        this.session = session;
        InitializeComponent();
        PreviewMouseDown += (_, _) => pointerNavigation = true;
        PreviewKeyDown += (_, _) => pointerNavigation = false;
        for (int i = 0; i < DayIds.Length; i++)
        {
            var key = DayIds[i];
            var content = new StackPanel { HorizontalAlignment = HorizontalAlignment.Center };
            content.Children.Add(new TextBlock { Text = DayLabels[i], TextAlignment = TextAlignment.Center });
            var summary = new TextBlock { TextAlignment = TextAlignment.Center, TextWrapping = TextWrapping.Wrap };
            AppearanceTypography.UseSize(summary, 11);
            content.Children.Add(summary);
            var day = new ListBoxItem
            {
                Content = content, Tag = key, MinHeight = 46, Padding = new Thickness(2),
                VerticalContentAlignment = VerticalAlignment.Center
            };
            AutomationProperties.SetName(day, DayLabels[i]);
            weekItems.Add(key, (day, summary));
            Week.Items.Add(day);
        }
        Week.SelectionChanged += (_, _) =>
        {
            if (ready && Week.SelectedItem is ListBoxItem { Tag: string day }) SelectDay(day);
        };
        JobBuilder.Expanded += (_, e) =>
        {
            if (e.Source != JobBuilder || !pointerNavigation) return;
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
            {
                if (JobBuilder.IsExpanded && pointerNavigation) SurfaceMotion.Reveal(Builder);
            }));
        };
        Row(Builder, "作战入口", category);
        Row(Builder, "作战分类", subcategory);
        fields["mission"] = Row(Builder, "任务类型", mission);
        Row(Builder, "城市 / 关卡", route);
        fields["difficulty"] = Row(Builder, "难度", difficulty);
        fields["stage"] = Row(Builder, "关卡", stage);
        fields["threat"] = Row(Builder, "威胁等级", threat);
        fields["formation"] = Row(Builder, "战斗队伍", formation);
        fields["capture"] = Row(Builder, "抓捕数量（0 默认）", capture);
        Row(Builder, "作战次数", count);
        Builder.Children.Add(Label("优先扫荡，无法扫荡时进入实战。"));
        add = Button("加入当天安排", () => Edit(AddJob));
        add.HorizontalAlignment = HorizontalAlignment.Right;
        add.SetResourceReference(StyleProperty, "PrimaryButtonStyle");
        Builder.Children.Add(add);
        category.SelectionChanged += (_, _) => { if (!synchronizing) UpdateSelectors(); };
        subcategory.SelectionChanged += (_, _) => { if (!synchronizing) UpdateRoutes(); };
        mission.SelectionChanged += (_, _) => { if (!synchronizing) UpdateRoutes(); };
        route.SelectionChanged += (_, _) => UpdateFields();
        JobActions.Children.Add(jobUp = Button("上移", () => MoveJob(-1)));
        JobActions.Children.Add(jobDown = Button("下移", () => MoveJob(1)));
        JobActions.Children.Add(jobCopy = Button("复制", () => Edit(() =>
        {
            var index = JobsList.SelectedIndex;
            if (index < 0 || Jobs.Count >= 50) return false;
            var job = (JsonObject)Jobs[index]!;
            var copy = Clone(job);
            if (countDrafts.TryGetValue(job, out var raw))
                copy["run_count"] = ParseCount(raw, weekday);
            Jobs.Insert(index + 1, copy);
            RenderJobs(index + 1);
            return true;
        })));
        JobActions.Children.Add(jobRemove = Button("删除", () => Edit(() =>
        {
            var index = JobsList.SelectedIndex;
            if (index < 0) return false;
            countDrafts.Remove((JsonObject)Jobs[index]!);
            Jobs.RemoveAt(index);
            RenderJobs(Math.Min(index, Jobs.Count - 1));
            return true;
        })));
        foreach (var (key, label) in Structural)
        {
            var check = Check(label);
            check.Margin = new Thickness(0, 3, 13, 3);
            check.Click += (_, _) => Edit(() =>
            {
                var previous = Keys(Types).ToList().IndexOf(key);
                if (check.IsChecked == true && previous < 0) Types.Add(key);
                else if (check.IsChecked != true && previous >= 0) Types.RemoveAt(previous);
                RenderStructural(check.IsChecked == true ? Keys(Types).ToList().IndexOf(key) : -1);
                return true;
            });
            structuralChecks.Add(key, check);
            StructuralOptions.Children.Add(check);
        }
        StructuralActions.Children.Add(typeUp = Button("上移类型", () => MoveType(-1)));
        StructuralActions.Children.Add(typeDown = Button("下移类型", () => MoveType(1)));
        JobsList.SelectionChanged += (_, _) => UpdateActions();
        StructuralList.SelectionChanged += (_, _) => UpdateActions();
        ResultDetails.Click += (_, _) => WorkflowView.ShowDetails(this, "作战执行详情", details);
        UpdateActions();
    }

    internal async Task LoadAsync()
    {
        if (ready) return;
        var operation = loadTask ??= LoadCoreAsync();
        try { await operation; }
        finally { if (loadTask == operation) loadTask = null; }
    }

    private void LoadRoutes()
    {
        if (routes.Count > 0) return;
        foreach (var row in Objects(Catalog(session, "battle_catalog.json")["routes"]))
        {
            var id = Text(row["route_id"]);
            var primary = Text(row["main_category"]);
            var parts = id.Split('.');
            if (primary == "ct")
            {
                var city = Text(row["city_name"], id);
                var type = Text(row["mission_type"]);
                routes.Add(new(id, primary, Text(row["ct_subcategory"]), type,
                    $"{city} · {Missions.GetValueOrDefault(type, type)}", city, []));
            }
            else if (primary == "gp" && parts.Length == 4 && parts[1] == "action_summary")
            {
                var open = (row["open_weekdays"] as JsonArray ?? new()).Select(n => (int)Int(n)).ToArray();
                routes.Add(new(id, primary, parts[1], parts[1],
                    $"{Groups.GetValueOrDefault(parts[2], parts[2])} · {Stages.GetValueOrDefault(parts[3], parts[3])}", "", open));
            }
        }
        if (routes.Count == 0) throw new InvalidOperationException("作战目录没有可用普通关卡。");
    }

    internal BattleProgress CreateProgress(JsonObject? inputs = null)
    {
        // Status can be restored before the plan editor opens.
        try { LoadRoutes(); }
        catch (Exception error) when (error is System.IO.IOException or UnauthorizedAccessException or System.Text.Json.JsonException or InvalidOperationException)
        {
            // Receipts still identify their routes when the local catalog is unavailable.
        }
        return new(id => routes.Find(route => route.Id == id)?.Label ?? id, id => Structural.GetValueOrDefault(id, id),
            inputs?["weekly_plan"]?["days"]?[GameDay] as JsonObject);
    }

    private async Task LoadCoreAsync()
    {
        try
        {
            var config = await Config(session, "battle");
            LoadRoutes();
            var weekly = Object(config["weekly_plan"]);
            var sourceDays = Object(weekly["days"] ?? config["days"] ?? (weekly.Count > 0 ? weekly : null));
            days = new JsonObject();
            for (int i = 0; i < DayIds.Length; i++)
            {
                var source = sourceDays.Count > 0 ? Object(sourceDays[DayIds[i]]) : config;
                var jobs = new JsonArray();
                var types = Keys(source["structural_types"]).Distinct().ToList();
                foreach (var job in Objects(source["jobs"]))
                {
                    var id = Text(job["route_id"]);
                    const string prefix = "gp.structural_exploration.";
                    if (id.StartsWith(prefix, StringComparison.Ordinal))
                    {
                        var key = id[prefix.Length..];
                        if (!types.Contains(key)) types.Add(key);
                        continue;
                    }
                    if (sourceDays.Count == 0 && routes.Find(x => x.Id == id) is { Days.Length: > 0 } known &&
                        !known.Days.Contains(i + 1)) continue;
                    var copy = Clone(job);
                    copy["run_count"] ??= JsonValue.Create(1);
                    jobs.Add(copy);
                }
                days[DayIds[i]] = new JsonObject { ["jobs"] = jobs, ["structural_types"] = Array(types) };
            }
            try { savedDays = CollectDays(); }
            catch (InvalidOperationException) { savedDays = Clone(days); }
            ready = true;
            Body.IsEnabled = true;
            Visible(RunResult, false);
            Week.SelectedItem = weekItems[weekday].Item;
            UpdateSelectors();
        }
        catch (Exception ex)
        {
            SetRunDetail($"作战计划未加载：{ex.Message}", "ErrorBrush");
            throw;
        }
    }

    internal JsonObject CollectInputs()
    {
        if (!ready) throw new InvalidOperationException("作战计划尚未加载。");
        return new JsonObject { ["weekly_plan"] = new JsonObject { ["schema_version"] = 1, ["days"] = CollectDays() } };
    }

    private JsonObject CollectDays()
    {
        var plan = Clone(days);
        foreach (var key in DayIds)
        {
            var jobs = Objects(Object(days[key])["jobs"]).ToArray();
            var copies = Objects(Object(plan[key])["jobs"]).ToArray();
            for (int i = 0; i < jobs.Length; i++)
                copies[i]["run_count"] = ParseCount(countDrafts.GetValueOrDefault(jobs[i], Text(jobs[i]["run_count"], "1")), key);
        }
        return plan;
    }

    private static int ParseCount(string raw, string day) =>
        int.TryParse(raw, out var count) && count is >= 1 and <= 9999 ? count :
            throw new InvalidOperationException($"{DayLabel(day)}的作战次数须填写 1 至 9999 的整数。");

    internal Task SaveAsync() => SaveSnapshot(CollectInputs());

    private async Task SaveSnapshot(JsonObject snapshot)
    {
        pendingSaves++;
        Changed?.Invoke();
        await saves.WaitAsync();
        try
        {
            await Save(session, "battle", snapshot);
            savedDays = Object(Object(snapshot["weekly_plan"])["days"]);
            SetEditNotice("");
        }
        finally
        {
            pendingSaves--;
            saves.Release();
            NotifyDraft();
        }
    }

    private async void Edit(Func<bool> change)
    {
        if (!ready || !editingEnabled || !IsEnabled) return;
        try
        {
            if (!change()) return;
            jobStates.Remove(weekday);
            RefreshJobStatuses();
            RefreshSummary();
            NotifyDraft();
            await SaveAsync();
        }
        catch (Exception ex) { SetEditNotice(ex.Message); }
    }

    private void SelectDay(string key)
    {
        var changed = weekday != key;
        if (changed) dayOffsets[weekday] = DayScroll.VerticalOffset;
        weekday = key;
        RenderJobs();
        RenderStructural();
        UpdateRoutes();
        RefreshSummary();
        if (!changed) return;
        DayScroll.ScrollToVerticalOffset(dayOffsets.GetValueOrDefault(key));
        if (pointerNavigation) SurfaceMotion.Reveal(DayContent);
    }

    private void NotifyDraft()
    {
        try { HasUnsavedChanges = !JsonNode.DeepEquals(CollectDays(), savedDays); }
        catch (InvalidOperationException) { HasUnsavedChanges = true; }
        Changed?.Invoke();
    }

    private void SetEditNotice(string text)
    {
        EditNotice.Text = text;
        Visible(EditNotice, text.Length > 0);
    }

    internal void SetEditingEnabled(bool enabled)
    {
        if (editingEnabled == enabled) return;
        editingEnabled = enabled;
        JobBuilder.IsEnabled = enabled;
        StructuralOptions.IsEnabled = enabled;
        foreach (var entry in jobCounts) entry.IsReadOnly = !enabled;
        UpdateActions();
    }

    private void UpdateActions()
    {
        var canEdit = ready && editingEnabled;
        var selectedJob = JobsList.SelectedIndex;
        jobUp.IsEnabled = canEdit && selectedJob > 0;
        jobDown.IsEnabled = canEdit && selectedJob >= 0 && selectedJob + 1 < Jobs.Count;
        jobCopy.IsEnabled = canEdit && selectedJob >= 0 && Jobs.Count < 50;
        jobRemove.IsEnabled = canEdit && selectedJob >= 0;
        var selectedType = StructuralList.SelectedIndex;
        typeUp.IsEnabled = canEdit && selectedType > 0;
        typeDown.IsEnabled = canEdit && selectedType >= 0 && selectedType + 1 < Types.Count;
    }

    internal void RefreshSummary()
    {
        if (!ready) return;
        var today = GameDay;
        foreach (var (key, (item, summary)) in weekItems)
        {
            var day = Object(days[key]);
            var runs = PlannedRuns(day);
            var typeCount = Keys(day["structural_types"]).Count();
            var work = runs == null ? "待修正" : runs > 0 ? $"{runs} 次" : typeCount > 0 ? $"构析 {typeCount}" : "无安排";
            summary.Text = work;
            summary.SetResourceReference(TextBlock.ForegroundProperty, key == today ? "AccentBrush" : "CaptionBrush");
            item.FontWeight = key == weekday ? FontWeights.SemiBold : FontWeights.Normal;
            AutomationProperties.SetItemStatus(item,
                $"{(key == today ? "今日，" : "")}{(runs.HasValue ? $"普通关卡 {runs} 次" : "作战次数待修正")}，构析 {typeCount} 类");
        }
        var todayPlan = Object(days[today]);
        var total = PlannedRuns(todayPlan);
        var types = Keys(todayPlan["structural_types"]).Select(key => Structural.GetValueOrDefault(key, key)).ToArray();
        TodaySummary.Text = total == 0 && types.Length == 0 ? $"今日（{DayLabel(today)}）无安排" :
            $"今日（{DayLabel(today)}）{(total.HasValue ? $"普通关卡 {total} 次" : "作战次数待修正")}" +
            (types.Length > 0 ? $" · 构析 {types.Length} 类" : "");
        var current = PlannedRuns(Day);
        DaySummary.Text = $"{DayLabel(weekday)} · {(current.HasValue ? $"普通关卡 {current} 次" : "作战次数待修正")} · 构析 {Types.Count} 类";
    }

    private long? PlannedRuns(JsonObject day)
    {
        long total = 0;
        foreach (var job in Objects(day["jobs"]))
        {
            var raw = countDrafts.GetValueOrDefault(job, Text(job["run_count"], "1"));
            if (int.TryParse(raw, out var count) && count is >= 1 and <= 9999) total += count;
            else return null;
        }
        return total;
    }

    private void UpdateSelectors()
    {
        synchronizing = true;
        subcategory.ItemsSource = (Key(category) == "ct" ? new[] { "tie_an", "regional_ops_center" } : ["action_summary"])
            .Select(key => new Choice(key, Subcategories[key])).ToArray();
        subcategory.SelectedIndex = 0;
        synchronizing = false;
        UpdateRoutes();
    }

    private void UpdateRoutes()
    {
        if (subcategory.SelectedIndex < 0) return;
        var previous = Key(route);
        var group = Key(subcategory);
        var number = System.Array.IndexOf(DayIds, weekday) + 1;
        Visible(fields["mission"], group == "tie_an");
        route.ItemsSource = routes.Where(r => r.Category == Key(category) && r.Subcategory == group &&
                (group != "tie_an" || r.Mission == Key(mission)) && (r.Days.Length == 0 || r.Days.Contains(number)))
            .Select(r => new Choice(r.Id, group == "tie_an" ? r.City : r.Label)).ToArray();
        route.SelectedValue = previous;
        if (route.SelectedIndex < 0) route.SelectedIndex = 0;
        UpdateFields();
    }

    private void UpdateFields()
    {
        var selected = routes.Find(x => x.Id == Key(route));
        var type = selected?.Mission;
        Visible(fields["stage"], type == "expel");
        Visible(fields["difficulty"], type is "expel" or "regional_ops" or "action_summary");
        Visible(fields["threat"], type == "regional_ops");
        Visible(fields["formation"], selected != null);
        Visible(fields["capture"], selected != null);
        add.IsEnabled = ready && selected != null && Jobs.Count < 50;
    }

    private bool AddJob()
    {
        if (routes.Find(x => x.Id == Key(route)) is not { } selected || Jobs.Count >= 50) return false;
        var item = new JsonObject { ["route_id"] = selected.Id, ["run_count"] = Parse(count, "作战次数", 1, 9999) };
        if (selected.Mission is "expel" or "regional_ops" or "action_summary") item["difficulty"] = int.Parse(Key(difficulty));
        if (selected.Mission == "expel") item["stage"] = Parse(stage, "关卡", 1, 3);
        if (selected.Mission == "regional_ops") item["threat_level"] = Parse(threat, "威胁等级", 1, 999);
        if (int.TryParse(Key(formation), out var team)) item["formation_index"] = team;
        var captures = Parse(capture, "抓捕数量", 0, 99);
        if (captures > 0) item["capture_count"] = captures;
        Jobs.Add(item);
        RenderJobs(Jobs.Count - 1);
        JobBuilder.IsExpanded = false;
        if (JobsList.ItemContainerGenerator.ContainerFromIndex(Jobs.Count - 1) is ListBoxItem row) row.Focus();
        else JobsList.Focus();
        return true;
    }

    private void MoveJob(int offset) => Edit(() =>
    {
        var index = JobsList.SelectedIndex;
        var destination = index + offset;
        if (!Move(Jobs, index, destination)) return false;
        RenderJobs(destination);
        return true;
    });

    private void MoveType(int offset) => Edit(() =>
    {
        var index = StructuralList.SelectedIndex;
        var destination = index + offset;
        if (!Move(Types, index, destination)) return false;
        RenderStructural(destination);
        return true;
    });

    private static bool Move(JsonArray array, int index, int destination)
    {
        if (index < 0 || destination < 0 || destination >= array.Count) return false;
        var node = array[index];
        array.RemoveAt(index);
        array.Insert(destination, node);
        return true;
    }

    private void RenderJobs(int selected = -1)
    {
        JobsList.Items.Clear();
        statusLabels.Clear();
        jobCounts.Clear();
        var statuses = jobStates.GetValueOrDefault(weekday) ?? [];
        var index = 0;
        foreach (var job in Objects(Jobs))
        {
            var identity = Text(job["route_id"]);
            var definition = routes.Find(x => x.Id == identity);
            var name = definition?.Label ?? identity;
            if (definition != null && definition.Days.Length > 0 &&
                !definition.Days.Contains(System.Array.IndexOf(DayIds, weekday) + 1)) name += "（当天未开放）";
            var fieldsText = new List<string>();
            if (job["stage"] != null) fieldsText.Add($"第 {Text(job["stage"])} 关");
            if (job["threat_level"] != null) fieldsText.Add($"威胁 {Text(job["threat_level"])}");
            if (job["difficulty"] != null) fieldsText.Add($"难度 {Text(job["difficulty"])}");
            if (job["formation_index"] != null) fieldsText.Add($"队伍 {Text(job["formation_index"])}");
            if (job["capture_count"] != null) fieldsText.Add($"抓捕 {Text(job["capture_count"])} 次");
            var grid = new Grid { Margin = new Thickness(1, 2, 1, 2), ToolTip = identity };
            grid.ColumnDefinitions.Add(new ColumnDefinition());
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(80) });
            var originalCount = Text(job["run_count"], "1");
            var entry = Field(countDrafts.GetValueOrDefault(job, originalCount));
            entry.MinWidth = 45;
            entry.IsReadOnly = !editingEnabled;
            jobCounts.Add(entry);
            var status = Label();
            SetJobStatus(status, index < statuses.Length ? statuses[index] : "");
            statusLabels.Add(status);
            var changedCount = false;
            entry.TextChanged += (_, _) =>
            {
                changedCount = true;
                if (entry.Text == originalCount) countDrafts.Remove(job);
                else countDrafts[job] = entry.Text;
                RefreshSummary();
                NotifyDraft();
            };
            entry.LostKeyboardFocus += (_, _) =>
            {
                if (!changedCount || !ReferenceEquals(job.Parent, Jobs) || !HasUnsavedChanges) return;
                changedCount = false;
                Edit(() => { _ = ParseCount(entry.Text, weekday); return true; });
            };
            System.Windows.Automation.AutomationProperties.SetName(entry, $"{name}作战次数");
            var rowText = new StackPanel();
            var title = Label($"{index + 1}. {name}");
            title.FontWeight = FontWeights.SemiBold;
            rowText.Children.Add(title);
            if (fieldsText.Count > 0)
            {
                var caption = Label(string.Join(" · ", fieldsText));
                caption.SetResourceReference(StyleProperty, "CaptionStyle");
                rowText.Children.Add(caption);
            }
            rowText.Children.Add(status);
            grid.Children.Add(rowText);
            var right = new DockPanel { Margin = new Thickness(7, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center };
            var suffix = Label("次");
            suffix.Margin = new Thickness(5, 0, 0, 0);
            DockPanel.SetDock(suffix, Dock.Right);
            right.Children.Add(suffix);
            right.Children.Add(entry);
            Grid.SetColumn(right, 1);
            grid.Children.Add(right);
            JobsList.Items.Add(grid);
            index++;
        }
        JobsList.SelectedIndex = selected;
        if (JobsList.SelectedItem is { } item) JobsList.ScrollIntoView(item);
        Visible(JobActions, Jobs.Count > 0);
        Visible(JobsList, Jobs.Count > 0);
        Visible(EmptyHint, Jobs.Count == 0);
        UpdateFields();
        UpdateActions();
    }

    private void RenderStructural(int selected = -1)
    {
        var keys = Keys(Types).ToArray();
        StructuralList.ItemsSource = keys.Select((key, i) => $"{i + 1}. {Structural.GetValueOrDefault(key, key)}").ToArray();
        StructuralList.SelectedIndex = selected;
        Visible(StructuralList, keys.Length > 0);
        Visible(StructuralActions, keys.Length > 0);
        foreach (var (key, check) in structuralChecks) check.IsChecked = keys.Contains(key);
        UpdateActions();
    }

    internal string UpdateRun(JsonObject data, bool terminal)
    {
        if (!ready) return "";
        var result = WorkflowView.ResultObject(data);
        if (Text(result["schema"]) != "resonance_pc.battle_plan_result.v1")
        {
            var message = WorkflowView.DetailText(data);
            if (terminal || message.Length > 0)
                SetRunDetail(message.Length > 0 ? message : "已收到作战结果。",
                    Text(data["failure_text"]).Length > 0 ? "ErrorBrush" : "CaptionBrush");
        }
        else
        {
            var effectiveDay = Text(result["weekday"]);
            var info = Text(result["stop_reason"]) switch
            {
                "insufficient_stamina" => "体力不足，已结束作战",
                "defeat" => "战败，已结束作战",
                "stage_attempts_exhausted" => "部分关卡挑战次数用尽，已记录未完成次数",
                _ => Text(result["status"]) switch
                {
                    "cancelled" => "已取消作战，后续流程不会执行",
                    "skipped" => "今日未安排作战",
                    "completed" when terminal => "已完成作战",
                    _ => "执行当天安排"
                }
            };
            var counts = Object(result["counts"]);
            var countsText = terminal && counts.Count > 0
                ? $" · 扫荡 {Int(counts["swept"])} 次，实战胜 {Int(counts["won"])} / 败 {Int(counts["lost"])}" : "";
            var brush = Text(result["stop_reason"]) is "insufficient_stamina" or "defeat" or "stage_attempts_exhausted" ? "WarningBrush" :
                Text(result["status"]) switch
                {
                    "completed" when terminal => "SuccessBrush", "cancelled" => "WarningBrush", "skipped" => "CaptionBrush", _ => "AccentBrush"
                };
            SetRunDetail($"{Text(result["effective_date"])} {DayLabel(effectiveDay)} · {info}{countsText}", brush);
            if (days[effectiveDay] is JsonObject)
            {
                var statuses = Objects(result["job_results"]).Select(job => Text(job["stop_reason"]) == "stage_attempts_exhausted"
                    ? $"未完成（次数用尽，余 {Int(job["not_started"])} 次）"
                    : WorkflowView.StateLabel(Text(job["status"]))).ToList();
                if (terminal && Object(days[effectiveDay])["jobs"] is JsonArray jobs)
                    while (statuses.Count < jobs.Count) statuses.Add("未执行");
                jobStates[effectiveDay] = statuses.ToArray();
                if (effectiveDay == weekday) RefreshJobStatuses();
            }
        }
        if (terminal)
        {
            details = WorkflowView.DetailText(data, includePayload: true);
            Visible(ResultDetails, details.Length > 0);
        }
        return RunDetail.Text;
    }

    internal void BeginRun()
    {
        if (!ready) return;
        jobStates.Remove(GameDay);
        SetRunDetail("正在执行今日安排。", "AccentBrush");
        Visible(ResultDetails, false);
        RefreshJobStatuses();
    }

    private void RefreshJobStatuses()
    {
        var statuses = jobStates.GetValueOrDefault(weekday) ?? [];
        for (int i = 0; i < statusLabels.Count; i++)
            SetJobStatus(statusLabels[i], i < statuses.Length ? statuses[i] : "");
    }

    private static void SetJobStatus(TextBlock status, string text)
    {
        status.Text = text;
        Visible(status, text.Length > 0);
        status.SetResourceReference(TextBlock.ForegroundProperty, text switch
        {
            "失败" or "超时" => "ErrorBrush", "完成" => "SuccessBrush",
            "执行中" => "AccentBrush", "已停止" => "WarningBrush", _ => "CaptionBrush"
        });
    }

    private void SetRunDetail(string text, string brush)
    {
        RunDetail.Text = text;
        RunDetail.SetResourceReference(TextBlock.ForegroundProperty, brush);
        Visible(RunResult, text.Length > 0);
    }

    private static string Key(ComboBox box) => box.SelectedValue as string ?? "";

    private static int Parse(TextBox field, string name, int min, int max) =>
        int.TryParse(field.Text, out var value) && value >= min && value <= max
            ? value : throw new InvalidOperationException($"{name}须填写 {min} 至 {max} 的整数。");

}
