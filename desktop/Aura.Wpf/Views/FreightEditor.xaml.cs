using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Numerics;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;
using static Aura.Wpf.WorkflowUi;

namespace Aura.Wpf;

public partial class FreightEditor : UserControl
{
    private sealed record FieldBinding(Action<JsonNode?> Load, Func<JsonNode?> Collect);
    private sealed class RouteDrag { }

    private readonly DesktopSession session;
    private readonly bool preview;
    private readonly Dictionary<string, FieldBinding> bindings = new();
    private readonly Dictionary<string, Grid> rows = new();
    private readonly Dictionary<string, CheckBox> switches = new();
    private readonly Dictionary<string, CheckBox> startupRefreshChecks = new();
    private readonly HashSet<string> startupRefresh = new();
    private readonly Dictionary<string, ComboBox> combos = new();
    private readonly Dictionary<string, CheckBox> islandChecks = new();
    private readonly Dictionary<string, TextBox> entries = new();
    private readonly List<StackPanel> parameterSections = new();
    private readonly List<Choice> fixedRoute = new();
    private readonly ListBox routeList = new() { MaxHeight = 150, MinHeight = 65 };
    private readonly TextBlock routeHint = Label();
    private readonly TextBlock modeHint = Label();
    private readonly TextBlock routeSummary = Label();
    private readonly TextBlock cityHint = Label();
    private readonly TextBlock carriageHint = Label();
    private readonly TextBlock endHint = Label();
    private readonly TextBlock arrivalHint = Label();
    private readonly TextBlock fixedPassengerHint = Label("固定线路暂不支持附加客运。");
    private readonly StackPanel freePanel = new();
    private readonly StackPanel fixedPanel = new();
    private readonly StackPanel jiaoziPanel = new();
    private readonly TextBlock returnHint = Label();
    private readonly RadioButton allowEmptyReturn = new() { Content = "允许空货舱返程", MinHeight = 30, IsChecked = true };
    private readonly RadioButton requireReturnGoods = new() { Content = "不允许空货舱返程", MinHeight = 30 };
    private readonly TextBlock investmentHint = Label("交子优先期间暂停蜃息岛操作、交易品投资和黑月本地采购。");
    private readonly StackPanel passengerPanel = new();
    private readonly StackPanel waterPanel = new();
    private readonly StackPanel bentoPanel = new();
    private readonly StackPanel medicinePanel = new();
    private readonly StackPanel trailerPanel = new();
    private readonly ComboBox startCity = new() { SelectedValuePath = nameof(Choice.Key) };
    private readonly ComboBox fixedEndCity = Combo(("", "由程序自动选择"));
    private bool refreshingFixedEndCity;
    private readonly ListBox bentoPriority = new() { MaxHeight = 75 };
    private readonly List<Choice> bentos = new();
    private readonly TextBlock bentoStatus = Label();
    private Button? unlockButton;
    private Button? prestigeButton;
    private Button? recruitButton;
    private Button? blackMoonButton;
    private JsonObject draft = new();
    private JsonObject savedDraft = new();
    private JsonObject market = new();
    private JsonObject passenger = new();
    private JsonObject medicines = new();
    private bool ready;
    private bool applying;
    private bool editingEnabled = true;
    private bool pointerNavigation;
    private bool marketSaving;
    private int pendingDraftWrites;
    private Task? loadTask;
    private readonly DispatcherTimer marketTimer = new() { Interval = TimeSpan.FromMilliseconds(350) };
    private readonly System.Threading.SemaphoreSlim saveGate = new(1, 1);
    private static readonly CultureInfo Invariant = CultureInfo.InvariantCulture;

    private static readonly Choice[] StartupProfileFields =
    [
        new("cargo", "货舱容量"), new("fatigue", "疲劳"),
        new("trade_level", "贸易等级"), new("passenger_level", "客运等级"), new("manufacturing_level", "制造等级"),
        new("city_reputation", "城市声望"), new("environmental_reputation", "环保声望"),
        new("sparkling_water", "气泡水剩余次数"), new("bento_count", "便当总数")
    ];
    private static readonly Choice[] StartupFields =
        [.. StartupProfileFields, new("carriages", "列车和车库"), new("passenger", "客运信息")];

    private static readonly string[] MarketKeys =
    [
        "market_source_mode", "market_refresh_interval_minutes", "market_proxy_mode", "market_proxy_port"
    ];
    private static readonly string[] JiaoziKeys =
    [
        "allow_empty_return", "target_jiaozi", "iron_purchase_limit", "opening_jiaozi_allowance", "book_min_jiaozi_gain"
    ];
    private static readonly HashSet<string> PreviewKeys = new(
    [
        "auto_passenger", "passenger_options", "carriage_pool", "start_city_id", "fatigue_budget", "cargo_capacity",
        "book_budget", "book_limit_per_stop", "trade_mode", "book_policy", "negotiation_policy", "negotiation_max_attempts",
        "fixed_route_city_ids", "fixed_end_city_id", "reposition_to_route", "target_profit", "book_profit_threshold",
        "book_waste_limit", "bargain_success_rates_bps", "bargain_step_bps", "raise_success_rates_bps",
        "raise_step_bps", "available_city_ids", "required_end_city_ids", "required_arrivals",
        "ignore_unmet_arrivals", "require_rubbish_recycling", "plan_sparkling_water", "city_prestige", "city_tax_rates_bps",
        "product_unlocks", "profit_objective", .. JiaoziKeys, .. MarketKeys
    ]);
    private static readonly Choice[] Cities =
    [
        new("1", "修格里城"), new("2", "铁盟哨站"), new("3", "七号自由港"), new("4", "澄明数据中心"),
        new("5", "阿妮塔战备工厂"), new("6", "阿妮塔能源研究所"), new("7", "荒原站"), new("8", "曼德矿场"),
        new("9", "淘金乐园"), new("10", "阿妮塔发射中心"), new("11", "海角城"), new("12", "云岫桥基地"),
        new("13", "汇流塔"), new("14", "远星大桥"), new("15", "岚心城"), new("16", "栖羽站"),
        new("17", "塔图站"), new("18", "黑月游乐城"), new("19", "贡露城"), new("20", "维蒂林场"),
        new("21", "武林源")
    ];
    private static readonly Choice[] BentoTypes = [new("work_meals", "工作餐"), new("love_bentos", "爱心便当")];

    public FreightEditor(DesktopSession session, bool preview = false)
    {
        this.session = session;
        this.preview = preview;
        InitializeComponent();
        PreviewMouseDown += (_, _) => pointerNavigation = true;
        PreviewKeyDown += (_, _) => pointerNavigation = false;
        ParameterTabs.SelectionChanged += (_, e) =>
        {
            if (e.Source == ParameterTabs && ready && pointerNavigation &&
                ParameterTabs.SelectedItem is TabItem { Content: FrameworkElement content })
                Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
                {
                    if (ParameterTabs.SelectedContent == content && pointerNavigation) SurfaceMotion.Reveal(content);
                }));
        };
        marketTimer.Tick += async (_, _) =>
        {
            marketTimer.Stop();
            await PersistMarketEditAsync();
        };
        session.ConfigSaved += async section =>
        {
            if (section == "market_proxy" && ready)
            {
                try { await RefreshSharedMarketAsync(); }
                catch (Exception ex) { ShowNotice(ex.Message); }
            }
        };
        Unloaded += (_, _) =>
        {
            if (!marketTimer.IsEnabled) return;
            marketTimer.Stop();
            _ = PersistMarketEditAsync();
        };
    }

    private string Section => preview ? "trade_preview" : "trade";
    internal bool IsReady => ready;
    internal bool IsSaving => pendingDraftWrites > 0 || marketSaving;
    internal bool HasUnsavedChanges { get; private set; }
    internal string OverviewSummary => ready ? RouteSummary(includeMode: true) : "";
    internal event Action? Changed;
    private JsonNode? lastTrailerCount;

    private void BuildParameterSections()
    {
        if (parameterSections.Count > 0) return;
        BuildRoute(ParameterSection("线路与预算"));
        BuildTrade(ParameterSection("交易与行情"));
        var extras = ParameterSection(preview ? "附加客运" : "附加任务");
        if (!preview) BuildJourney(extras);
        BuildPassenger(extras);
        if (!preview)
        {
            BuildRecovery(ParameterSection("疲劳恢复"));
            BuildStartupRefresh(ParameterSection("开局识别"));
        }
    }

    private StackPanel ParameterSection(string title)
    {
        var panel = Tab(ParameterTabs, title);
        panel.IsEnabled = editingEnabled;
        parameterSections.Add(panel);
        return panel;
    }

    internal void SetEditingEnabled(bool enabled)
    {
        if (editingEnabled == enabled) return;
        editingEnabled = enabled;
        foreach (var panel in parameterSections) panel.IsEnabled = enabled;
    }

    internal async Task ApplyArrivalTimeoutAsync(JsonNode? value)
    {
        if (preview || value == null) return;
        if (loadTask is { } loading) await loading;
        const string key = "arrival_timeout_seconds";
        if (!ready || JsonNode.DeepEquals(draft[key], value)) return;
        applying = true;
        try
        {
            bindings[key].Load(value);
            draft[key] = value.DeepClone();
            savedDraft[key] = bindings[key].Collect();
        }
        finally { applying = false; }
        Edited();
    }

    public async Task LoadAsync()
    {
        if (ready) return;
        var operation = loadTask ??= LoadCoreAsync();
        try { await operation; }
        finally { if (loadTask == operation) loadTask = null; }
    }

    private async Task LoadCoreAsync()
    {
        try
        {
            var config = preview ? Config(session, Section) : session.ReadInitialConfigAsync(Section);
            var proxy = Config(session, "market_proxy");
            BuildParameterSections();
            await Task.WhenAll(config, proxy);
            draft = Clone(await config);
            startupRefresh.Clear();
            startupRefresh.UnionWith(Keys(draft["startup_refresh"]));
            market = Clone(await proxy);
            passenger = Object(draft["passenger_options"]);
            medicines = Object(draft["fatigue_medicine_limits"]);
            draft["passenger_options"] = passenger.DeepClone();
            var mode = Flag(draft["books_enabled"], draft["book_budget"] == null || Int(draft["book_budget"]) > 0)
                ? (Flag(draft["books_unlimited"], draft["book_budget"] == null) ? "unlimited" : "finite")
                : "none";
            applying = true;
            foreach (var (key, binding) in bindings)
            {
                JsonNode? node;
                if (key == "book_usage") node = JsonValue.Create(mode);
                else if (key.StartsWith("passenger.", StringComparison.Ordinal)) node = passenger[key[10..]];
                else if (key.StartsWith("medicine.", StringComparison.Ordinal)) node = medicines[key[9..]];
                else if (MarketKeys.Contains(key)) node = market[key];
                else node = draft[key];
                binding.Load(node);
            }
            fixedRoute.Clear();
            foreach (var key in Keys(draft["fixed_route_city_ids"]))
                fixedRoute.Add(Cities.FirstOrDefault(city => city.Key == key) ?? new Choice(key, key));
            bentos.Clear();
            foreach (var key in Keys(draft["bento_priority"]))
                if (BentoTypes.FirstOrDefault(x => x.Key == key) is { } bento) bentos.Add(bento);
            RefreshList(routeList, fixedRoute);
            RefreshList(bentoPriority, bentos);
            UpdateStartCities(Text(draft["start_city_id"]));
            ready = true;
            ParameterTabs.IsEnabled = true;
            ShowNotice("");
        }
        catch (Exception ex)
        {
            ShowNotice(ex.Message);
            throw;
        }
        finally
        {
            applying = false;
        }
        RefreshControls();
        try { savedDraft = CollectDraft(); }
        catch (InvalidOperationException)
        {
            // Keep older invalid inputs editable and surface their validation in the workflow.
        }
    }

    public async Task SaveAsync()
    {
        if (!ready) await LoadAsync();
        marketTimer.Stop();
        await saveGate.WaitAsync();
        try
        {
            var values = CollectDraft();
            var proxy = CollectMarket();
            await Save(session, Section, values);
            savedDraft = Clone(values);
            if (!preview) draft["arrival_timeout_seconds"] = values["arrival_timeout_seconds"]?.DeepClone();
            await SaveMarketChangesAsync(proxy);
            ShowNotice("");
        }
        finally
        {
            saveGate.Release();
            Edited();
        }
    }

    public JsonObject CollectInputs()
    {
        if (pendingDraftWrites > 0) throw new InvalidOperationException("正在保存货运参数。");
        var values = CollectDraft();
        var proxy = CollectMarket();
        bool fixedMode = Text(values["trade_mode"]) == "fixed";
        bool jiaozi = !fixedMode && Text(values["profit_objective"]) == "jiaozi";
        List<string> cities = Keys(values[fixedMode ? "fixed_route_city_ids" : "available_city_ids"]).ToList();
        var end = Keys(values["required_end_city_ids"]).ToArray();
        var start = Text(values["start_city_id"]);
        if (jiaozi)
        {
            if (!cities.Contains("21")) cities.Add("21");
            if (!cities.Any(id => id != "21")) throw new InvalidOperationException("交子优先至少需要选择一座普通供货城。");
            if (preview && start == "21" && !Flag(values["allow_empty_return"], true) && Int(values["opening_jiaozi_allowance"]) == 0)
                throw new InvalidOperationException("从武林源出发且须带货返程，请填写可用开局交子，或允许空货舱返程。");
            values["available_city_ids"] = Array(cities);
            values.Remove("book_profit_threshold");
            if (!preview)
            {
                values["auto_cape_island_investment"] = false;
                values["auto_trade_goods_investment"] = false;
                values["auto_black_moon_local_purchase"] = false;
            }
        }
        else
        {
            Remove(values, JiaoziKeys);
            values.Remove("profit_objective");
            if (cities.Contains("21") || (!fixedMode && end.Contains("21")) || start == "21")
                throw new InvalidOperationException("武林源仅支持「不定线路」中的「交子优先」。请切换收益偏好或移除武林源。");
            if (values["passenger_options"] is JsonObject options && options["recruitment_city_ids"] is JsonArray stations)
                options["recruitment_city_ids"] = Array(Keys(stations).Where(id => id != "21"));
        }
        if (cities.Count < 2)
            throw new InvalidOperationException(fixedMode ? "固定线路至少需要两个城市。" : "参与规划城市至少需要两个。");
        if (preview && (start.Length == 0 || (!fixedMode && !cities.Contains(start))))
            throw new InvalidOperationException("请选择有效的试算起始城市。");
        if (fixedMode)
        {
            if (cities.Zip(cities.Skip(1)).Any(pair => pair.First == pair.Second))
                throw new InvalidOperationException("固定线路不能连续选择相同城市。");
            if (values["fixed_end_city_id"] != null && !cities.Contains(Text(values["fixed_end_city_id"])))
                throw new InvalidOperationException("固定线路终点必须从线路中已有的城市选择。");
            Remove(values, "available_city_ids", "required_end_city_ids", "target_profit",
                "required_arrivals", "ignore_unmet_arrivals", "require_rubbish_recycling");
            values["auto_passenger"] = false;
        }
        else
        {
            if (values["required_end_city_ids"] != null && (end.Length == 0 || end.Any(x => !cities.Contains(x))))
                throw new InvalidOperationException("请指定参与规划的终点城市，或选择自动终点。");
            var arrivals = Object(values["required_arrivals"]);
            if (!Flag(values["ignore_unmet_arrivals"]) && arrivals.Any(x => !cities.Contains(x.Key)))
                throw new InvalidOperationException("最低到达次数中的城市未参与规划，请修改城市或次数。");
            if (arrivals.Count == 0) Remove(values, "required_arrivals", "ignore_unmet_arrivals");
            if (!Flag(values["require_rubbish_recycling"])) values.Remove("require_rubbish_recycling");
            if (jiaozi || !Flag(values["target_profit_enabled"])) values.Remove("target_profit");
            else if (Int(values["target_profit"]) <= 0)
                throw new InvalidOperationException("请填写正的预计收益目标。");
            Remove(values, "fixed_route_city_ids", "fixed_end_city_id", "reposition_to_route");
        }

        if (values["book_budget"] != null && Int(values["book_budget"]) == 0)
            Remove(values, "book_policy", "book_profit_threshold", "book_waste_limit", "book_limit_per_stop");
        else if (Text(values["book_policy"]) == "fill") values.Remove("book_profit_threshold");
        else values.Remove("book_waste_limit");
        if (Int(values["book_limit_per_stop"]) == 0) values.Remove("book_limit_per_stop");
        if (Text(values["negotiation_policy"]) == "disabled") values.Remove("negotiation_max_attempts");

        Remove(values, "books_enabled", "books_unlimited", "finite_book_budget", "target_profit_enabled");
        if (!preview)
        {
            values.Remove("start_city_id");
            CheckRecovery(values, "auto_sparkling_water", "sparkling_water", "气泡水");
            CheckRecovery(values, "auto_bento", "bento", "便当", "bento_priority");
            CheckRecovery(values, "use_fatigue_medicine", "fatigue_medicine", "疲劳药", "fatigue_medicine_limits");
            if (Flag(values["auto_bento"]) && !Keys(values["bento_priority"]).Any())
                throw new InvalidOperationException("自动吃便当开启时，便当类型至少选择一种。");
            if (Flag(values["auto_black_moon_local_purchase"])) _ = Catalog(session, "black_moon_local_shop_catalog.json");
        }
        else
        {
            foreach (var key in values.Select(x => x.Key).Where(key => !PreviewKeys.Contains(key)).ToArray())
                values.Remove(key);
        }
        if (Text(proxy["market_proxy_mode"]) == "manual" && proxy["market_proxy_port"] == null)
            throw new InvalidOperationException("手动代理需要填写 1–65535 的本机代理端口。");
        Merge(values, proxy);
        return values;
    }

    private JsonObject CollectDraft()
    {
        if (!ready) throw new InvalidOperationException("货运参数尚未加载。");
        var values = new JsonObject();
        foreach (var (key, binding) in bindings)
        {
            if (key == "book_usage" || MarketKeys.Contains(key) || key.StartsWith("passenger.") || key.StartsWith("medicine."))
                continue;
            try { values[key] = binding.Collect(); }
            catch (InvalidOperationException) when (
                (!Jiaozi && JiaoziKeys.Contains(key)) ||
                (Jiaozi && key is ("target_profit" or "book_profit_threshold")) ||
                (key == "book_min_jiaozi_gain" && Selection("book_usage") == "none"))
            {
                // A hidden amount left mid-edit must not block another objective.
                values[key] = (savedDraft[key] ?? draft[key])?.DeepClone();
                if (values[key] == null && key is ("opening_jiaozi_allowance" or "book_min_jiaozi_gain"))
                    values[key] = 0;
            }
        }
        foreach (var key in new[] { "available_city_ids", "required_end_city_ids", "fixed_end_city_id", "required_arrivals",
                     "city_prestige", "city_tax_rates_bps", "product_unlocks" })
            values[key] = draft[key]?.DeepClone();
        values["carriage_pool"] = Object(draft["carriage_pool"]).DeepClone();
        values["passenger_options"] = CollectPassengerOptions();
        values["fixed_route_city_ids"] = Array(fixedRoute.Select(x => x.Key));
        if (preview) values["start_city_id"] = startCity.SelectedValue as string ?? "";
        var usage = Selection("book_usage");
        values["books_enabled"] = usage != "none";
        values["books_unlimited"] = usage == "unlimited";
        values["book_budget"] = usage == "unlimited" ? null :
            usage == "finite" ? values["finite_book_budget"]?.DeepClone() : JsonValue.Create(0);
        if (Int(values["target_profit"]) == 0) values["target_profit"] = null;
        if (!preview)
        {
            values["startup_refresh"] = StartupSelection();
            var currentMedicines = Clone(medicines);
            foreach (var (key, binding) in bindings.Where(x => x.Key.StartsWith("medicine.")))
                currentMedicines[key[9..]] = binding.Collect();
            values["fatigue_medicine_limits"] = currentMedicines;
            values["bento_priority"] = Array(bentos.Select(x => x.Key));
            foreach (var key in new[] { "black_moon_purchase_table", "black_moon_purchase_record_scope" })
                values[key] = draft[key]?.DeepClone();
        }
        return values;
    }

    private JsonObject CollectPassengerOptions()
    {
        var values = Clone(passenger);
        foreach (var (key, binding) in bindings.Where(x => x.Key.StartsWith("passenger.", StringComparison.Ordinal)))
            values[key[10..]] = binding.Collect();
        return values;
    }

    private JsonObject CollectMarket()
    {
        var result = new JsonObject();
        foreach (var key in MarketKeys) result[key] = bindings[key].Collect();
        return result;
    }

    private async Task SaveMarketChangesAsync(JsonObject current)
    {
        var changed = new JsonObject();
        foreach (var key in MarketKeys)
            if (!JsonNode.DeepEquals(market[key], current[key])) changed[key] = current[key]?.DeepClone();
        if (changed.Count != 0)
        {
            var response = await Save(session, "market_proxy", changed);
            Merge(market, changed);
            if (response["value"] is JsonObject stored) ApplySharedMarket(stored);
        }
    }

    private async Task PersistMarketEditAsync()
    {
        if (!ready) return;
        await saveGate.WaitAsync();
        marketSaving = true;
        Changed?.Invoke();
        try
        {
            await SaveMarketChangesAsync(CollectMarket());
            ShowNotice("");
        }
        catch (Exception ex) { ShowNotice(ex.Message); }
        finally
        {
            marketSaving = false;
            saveGate.Release();
            Edited();
        }
    }

    internal async Task RefreshSharedMarketAsync()
    {
        if (!ready) return;
        var latest = await Config(session, "market_proxy");
        ApplySharedMarket(latest);
    }

    private void ApplySharedMarket(JsonObject latest)
    {
        applying = true;
        try
        {
            foreach (var key in MarketKeys)
            {
                JsonNode? local;
                try { local = bindings[key].Collect(); }
                catch (InvalidOperationException) { continue; }
                if (JsonNode.DeepEquals(market[key], local)) bindings[key].Load(latest[key]);
                market[key] = latest[key]?.DeepClone();
            }
        }
        finally { applying = false; }
        Edited();
    }

    private static void CheckRecovery(JsonObject values, string enabled, string prefix, string label, string? extra = null)
    {
        var start = $"{prefix}_start_threshold";
        var stop = $"{prefix}_stop_threshold";
        if (!Flag(values[enabled]))
        {
            Remove(values, start, stop);
            if (extra != null) values.Remove(extra);
            return;
        }
        if (Int(values[start], -1) <= Int(values[stop], -1) || Int(values[stop], -1) < 0)
            throw new InvalidOperationException($"{label}启动阈值须大于停止下限，且停止下限不小于 0。");
    }

    private static void Remove(JsonObject values, params string[] keys)
    {
        foreach (var key in keys) values.Remove(key);
    }

    private void BuildRoute(StackPanel panel)
    {
        var routeLead = new StackPanel();
        routeSummary.FontWeight = FontWeights.SemiBold;
        routeSummary.SetResourceReference(TextBlock.ForegroundProperty, "AccentBrush");
        routeLead.Children.Add(routeSummary);
        var modes = new StackPanel { Orientation = Orientation.Horizontal };
        var free = new RadioButton { Content = "不定线路", MinHeight = 32, Margin = new Thickness(0, 0, 18, 0), IsChecked = true };
        var fixedMode = new RadioButton { Content = "固定线路", MinHeight = 32 };
        modes.Children.Add(free);
        modes.Children.Add(fixedMode);
        routeLead.Children.Add(modes);
        free.Checked += (_, _) => ModeChanged();
        fixedMode.Checked += (_, _) => ModeChanged();
        bindings["trade_mode"] = new(n =>
        {
            if (Text(n) == "fixed") fixedMode.IsChecked = true;
            else free.IsChecked = true;
        }, () => JsonValue.Create(fixedMode.IsChecked == true ? "fixed" : "free"));
        modeHint.SetResourceReference(StyleProperty, "CaptionStyle");
        routeLead.Children.Add(modeHint);
        var lead = new Border { Child = routeLead, Padding = new Thickness(10, 5, 10, 5), Margin = new Thickness(0, 2, 0, 2) };
        lead.SetResourceReference(StyleProperty, "InsetStyle");
        panel.Children.Add(lead);
        Select(panel, "profit_objective", "收益偏好", ("profit", "常规收益"), ("jiaozi", "交子优先"));
        panel.Children.Add(jiaoziPanel);
        BuildJiaoziOptions();
        panel.Children.Add(Label("货运预算", true));
        Number(panel, "fatigue_budget", "疲劳预算", 0, 100000, 700);
        Number(panel, "cargo_capacity", "货舱容量", 1, 100000, 750);
        entries["cargo_capacity"].ToolTip = preview
            ? "试算采用填写的货舱容量。"
            : "货运采用填写的容量。勾选开局识别的「货舱容量」后，每趟使用现场读取的上限。";
        Row(panel, "车厢调度限制", PopupButton("设置车厢", EditCarriagePool));
        panel.Children.Add(carriageHint);
        Toggle(panel, "plan_sparkling_water", "至少喝一次气泡水");
        switches["plan_sparkling_water"].ToolTip = "从原有路线中选择可喝免费气泡水最多的休息区。试算使用已保存的数据，运行使用现场读数。";
        if (preview)
        {
            Row(panel, "试算当前城市", startCity);
            startCity.SelectionChanged += (_, _) => Edited();
        }
        panel.Children.Add(freePanel);
        panel.Children.Add(fixedPanel);
        freePanel.Children.Add(Label("线路约束", true));
        Row(freePanel, "参与城市与次数", PopupButton("编辑城市与到达次数", EditArrivals));
        freePanel.Children.Add(cityHint);
        freePanel.Children.Add(arrivalHint);
        Row(freePanel, "终点城市", PopupButton("设置终点", EditEndCities));
        freePanel.Children.Add(endHint);
        Toggle(freePanel, "ignore_unmet_arrivals", "无法满足时，忽略最低到达次数");
        Toggle(freePanel, "require_rubbish_recycling", "倒一次垃圾");
        Toggle(freePanel, "target_profit_enabled", "预计净收益目标");
        switches["target_profit_enabled"].ToolTip = "开启附加客运时，目标计入货运税后净收益与预计客运收入。";
        Number(freePanel, "target_profit", "目标净收益（万）", 0, 100000000, 0, 4, 10000);

        fixedPanel.Children.Add(Label("线路顺序", true));
        var picker = Combo(Cities.Where(city => city.Key != "21").ToArray());
        AutomationProperties.SetName(picker, "选择要添加的城市");
        AutomationProperties.SetName(routeList, "固定线路的城市顺序");
        ScrollViewer.SetHorizontalScrollBarVisibility(routeList, ScrollBarVisibility.Disabled);
        var add = new DockPanel { Margin = new Thickness(0, 0, 0, 5) };
        var append = Button("追加一站", () =>
        {
            if (!editingEnabled || !IsEnabled) return;
            if (picker.SelectedItem is not Choice choice) return;
            fixedRoute.Add(choice);
            RefreshList(routeList, fixedRoute, fixedRoute.Count - 1);
            Edited();
        });
        DockPanel.SetDock(append, Dock.Right);
        add.Children.Add(append);
        add.Children.Add(picker);
        fixedPanel.Children.Add(add);
        fixedPanel.Children.Add(routeList);
        var actions = new WrapPanel { Margin = new Thickness(0, 4, 0, 0) };
        var up = Button("上移", () => Move(fixedRoute, routeList, routeList.SelectedIndex, routeList.SelectedIndex - 1));
        var down = Button("下移", () => Move(fixedRoute, routeList, routeList.SelectedIndex, routeList.SelectedIndex + 1));
        var remove = Button("移除", RemoveSelected);
        actions.Children.Add(up);
        actions.Children.Add(down);
        actions.Children.Add(remove);
        fixedPanel.Children.Add(actions);
        routeList.SelectionChanged += (_, _) => RefreshRouteActions();
        routeList.PreviewKeyDown += (_, e) =>
        {
            if (e.Key != Key.Delete || !editingEnabled) return;
            RemoveSelected();
            e.Handled = true;
        };
        routeList.MouseDoubleClick += (_, e) =>
        {
            if (e.OriginalSource is DependencyObject source &&
                ItemsControl.ContainerFromElement(routeList, source) is ListBoxItem)
                RemoveSelected();
        };
        Reorder<RouteDrag>(routeList, (from, to) => Move(fixedRoute, routeList, from, to), () => editingEnabled);
        RefreshRouteActions();
        AutomationProperties.SetName(fixedEndCity, "固定线路终点城市");
        Row(fixedPanel, "终点城市", fixedEndCity);
        fixedEndCity.SelectionChanged += (_, _) =>
        {
            if (refreshingFixedEndCity || !ready || fixedEndCity.SelectedItem is not Choice city) return;
            draft["fixed_end_city_id"] = city.Key.Length == 0 ? null : JsonValue.Create(city.Key);
            Edited();
        };
        fixedPanel.Children.Add(routeHint);
        Toggle(fixedPanel, "reposition_to_route", "导航到线路起点");

        void RemoveSelected()
        {
            var index = routeList.SelectedIndex;
            if (!editingEnabled || !IsEnabled || index < 0) return;
            fixedRoute.RemoveAt(index);
            RefreshList(routeList, fixedRoute, Math.Min(index, fixedRoute.Count - 1));
            Edited();
        }

        void RefreshRouteActions()
        {
            var index = routeList.SelectedIndex;
            up.IsEnabled = index > 0;
            down.IsEnabled = index >= 0 && index < fixedRoute.Count - 1;
            remove.IsEnabled = index >= 0;
        }
    }

    private void BuildJiaoziOptions()
    {
        var returns = new WrapPanel();
        allowEmptyReturn.Margin = new Thickness(0, 0, 16, 0);
        returns.Children.Add(allowEmptyReturn);
        returns.Children.Add(requireReturnGoods);
        Row(jiaoziPanel, "返程方式", returns);
        bindings["allow_empty_return"] = new(n =>
        {
            if (Flag(n, true)) allowEmptyReturn.IsChecked = true;
            else requireReturnGoods.IsChecked = true;
        }, () => JsonValue.Create(allowEmptyReturn.IsChecked == true));
        allowEmptyReturn.Checked += (_, _) => Edited();
        requireReturnGoods.Checked += (_, _) => Edited();
        returnHint.SetResourceReference(StyleProperty, "CaptionStyle");
        jiaoziPanel.Children.Add(returnHint);
        Number(jiaoziPanel, "target_jiaozi", "目标净增交子", 1, long.MaxValue, null);
        Number(jiaoziPanel, "iron_purchase_limit", "铁盟币采购预算", 1, long.MaxValue, null);
        Number(jiaoziPanel, "opening_jiaozi_allowance", "可用开局交子", 0, long.MaxValue, 0);
        entries["target_jiaozi"].ToolTip = "填本趟想增加的交子数，扣除返程采购。留空时按所选返程方式规划。";
        entries["iron_purchase_limit"].ToolTip = "本趟累计含税采购预算，返程卖货不返还额度。留空不限。";
        entries["opening_jiaozi_allowance"].ToolTip = "可用于返程采购的已有交子。若从武林源出发且必须带货，请填写可用额度。";
        var help = Label("目标和预算留空不限。开局交子填 0 时，按本趟赚取的交子规划返程采购。金额均为估算，实际支出可能超出预算。");
        help.SetResourceReference(StyleProperty, "CaptionStyle");
        jiaoziPanel.Children.Add(help);
    }

    private void BuildTrade(StackPanel panel)
    {
        panel.Children.Add(Label("进货书", true));
        Select(panel, "book_usage", "用书额度", ("none", "不用书"), ("finite", "限量用书"), ("unlimited", "无限用书"));
        Number(panel, "finite_book_budget", "有限书数", 0, 100000, 0);
        Number(panel, "book_limit_per_stop", "单站用书上限（0 不限）", 0, int.MaxValue, 0);
        Select(panel, "book_policy", "用书策略", ("profit", "收益优先"), ("fill", "优先满仓"));
        Number(panel, "book_profit_threshold", "单本收益阈值（万）", 0, 1000000000, 50, 4, 10000);
        Number(panel, "book_min_jiaozi_gain", "每本最低增量（交子）", 0, long.MaxValue, 0);
        Number(panel, "book_waste_limit", "浪费上限", 0, int.MaxValue, 0);
        panel.Children.Add(Label("协商", true));
        Select(panel, "negotiation_policy", "协商策略", ("auto", "程序决定"), ("required", "每次买卖都协商"), ("disabled", "不协商"));
        Number(panel, "negotiation_max_attempts", "协商尝试上限", 1, 6, 5);
        Rates(panel, "bargain_success_rates_bps", "砍价成功率（%）");
        Number(panel, "bargain_step_bps", "砍价幅度（%）", 0.01m, 20, 10, 2, 100);
        Rates(panel, "raise_success_rates_bps", "抬价成功率（%）");
        Number(panel, "raise_step_bps", "抬价幅度（%）", 0.01m, 20, 10, 2, 100);
        panel.Children.Add(Label("声望与商品", true));
        Row(panel, "声望 / 税率", prestigeButton = PopupButton("设置声望与税率", EditPrestige));
        Row(panel, "商品解锁", unlockButton = PopupButton("设置商品解锁", EditProductUnlocks));
        panel.Children.Add(Label("行情连接", true));
        Select(panel, "market_source_mode", "行情来源", ("automatic", "自动"), ("columba", "科伦巴直连"), ("mirror", "蜜瓜转接"));
        Number(panel, "market_refresh_interval_minutes", "价格刷新间隔（分钟）", 1, int.MaxValue, 10);
        Select(panel, "market_proxy_mode", "连接方式", ("automatic", "自动连接"), ("manual", "手动代理"));
        Number(panel, "market_proxy_port", "本机代理端口", 1, 65535, null);
        if (!preview) Toggle(panel, "allow_stale_market", "允许历史行情");
    }

    private void BuildJourney(StackPanel panel)
    {
        panel.Children.Add(Label("行车", true));
        Number(panel, "arrival_timeout_seconds", "到站等待上限（分钟）", 1, 240, 60, 0, 60);
        Toggle(panel, "auto_pickup", "自动拣货");
        Number(panel, "auto_pickup_interval_sec", "拣货点击间隔（秒）", 0.1m, 60, 0.5m, 2, fractionalResult: true);
        Toggle(panel, "auto_trailer", "自动拖车");
        panel.Children.Add(trailerPanel);
        var count = AddEntry(trailerPanel, "trailer_daily_first_n", "当天前 X 次");
        bindings["trailer_daily_first_n"] = new(
            n =>
            {
                lastTrailerCount = n?.DeepClone() ?? JsonValue.Create(1);
                count.Text = Text(lastTrailerCount);
            },
            () =>
            {
                if (Regex.IsMatch(count.Text, @"^[0-9]+$") && BigInteger.TryParse(count.Text, out var number) && number > 0)
                {
                    lastTrailerCount = JsonNode.Parse(number.ToString(Invariant));
                    return lastTrailerCount?.DeepClone();
                }
                if (!Checked("auto_trailer")) return lastTrailerCount?.DeepClone() ?? JsonValue.Create(1);
                throw new InvalidOperationException("拖车当天前 X 次必须为正整数。");
            });
        Select(trailerPanel, "trailer_payment", "支付方式", ("gold", "铁盟币"), ("mileage", "里程点"));
        trailerPanel.Children.Add(Label("优先用于本轮里程最长的 X 段；到对应路段才检查当天前 X 次资格。会消耗所选货币。"));
        panel.Children.Add(Label("行驶辅助", true));
        Toggle(panel, "auto_escort", "自动护卫队员迎击");
        panel.Children.Add(Label("到站操作", true));
        Toggle(panel, "auto_cape_island_investment", "到达海角城时前往蜃息岛");
        var islandOptions = new WrapPanel();
        rows["cape_island_actions"] = Row(panel, "海岛操作", islandOptions);
        foreach (var action in CapeIslandAction.Ordered)
        {
            var check = Check(action.Label);
            check.Margin = new Thickness(0, 2, 16, 2);
            check.Click += (_, _) => Edited();
            islandChecks.Add(action.Key, check);
            islandOptions.Children.Add(check);
        }
        bindings.Add("cape_island_actions", new(value =>
        {
            var selected = CapeIslandAction.Read(value, draft["cape_island_action"]);
            foreach (var action in CapeIslandAction.Ordered)
                islandChecks[action.Key].IsChecked = selected.Contains(action);
        }, () => Array(SelectedIslandActions().Select(action => action.Key))));
        Toggle(panel, "auto_rubbish_recycling", "垃圾回收");
        investmentHint.SetResourceReference(StyleProperty, "CaptionStyle");
        panel.Children.Add(investmentHint);
        Toggle(panel, "auto_trade_goods_investment", "交易品投资");
        Number(panel, "trade_goods_investment_mode", "目标等级", 1, 20, 10);
        Toggle(panel, "auto_black_moon_local_purchase", "黑月本地采购");
        rows["black_moon_purchase_table"] = Row(panel, "采购商品", blackMoonButton = PopupButton("选择商品", EditBlackMoon));
    }

    private void BuildPassenger(StackPanel panel)
    {
        panel.Children.Add(Label("客运", true));
        Toggle(panel, "auto_passenger", "附加客运");
        switches["auto_passenger"].ToolTip = "货运开始时读取客运信息。客舱为空时才安排本趟揽客。";
        panel.Children.Add(fixedPassengerHint);
        panel.Children.Add(passengerPanel);
        Row(passengerPanel, "揽客站点", recruitButton = PopupButton("全部站点", EditRecruitment));
        Number(passengerPanel, "passenger.max_flyers", "本次传单用量上限", 0, int.MaxValue, null);
        entries["passenger.max_flyers"].ToolTip = "留空按客运等级自动计算。0 张时跳过揽客；按实际扣券记账。";
        Number(passengerPanel, "passenger.min_trip_revenue", "单次客运收益下限", 0, int.MaxValue, 0);
        Number(passengerPanel, "passenger.seat_level", "硬座等级", 1, 5, 5);
        Number(passengerPanel, "passenger.furniture_bonus_bps", "家具收益加成（%）", 0, 10000, 0, 2, 100);
    }

    private JsonArray StartupSelection() =>
        Array(StartupFields.Select(field => field.Key).Where(startupRefresh.Contains));

    private void BuildStartupRefresh(StackPanel panel)
    {
        panel.Children.Add(Label("每次正式货运都会读取已勾选的项目。当前功能必需的项目会自动勾选并锁定。"));
        foreach (var title in new[] { "当前城市", "市场行情" })
        {
            var check = Check(title);
            check.IsChecked = true;
            check.IsEnabled = false;
            check.ToolTip = "货运规划所需。";
            panel.Children.Add(check);
        }
        foreach (var field in StartupFields)
        {
            var check = Check(field.Label);
            startupRefreshChecks.Add(field.Key, check);
            panel.Children.Add(check);
            check.Click += async (_, _) =>
            {
                if (!ready) return;
                if (check.IsChecked == true) startupRefresh.Add(field.Key);
                else startupRefresh.Remove(field.Key);
                try { await CommitPatch(new JsonObject { ["startup_refresh"] = StartupSelection() }); }
                catch (Exception ex) { Error(this, "开局识别设置未保存", ex); }
            };
        }
    }

    private void SyncStartupRefresh(bool fixedMode)
    {
        if (preview) return;
        bool water = Checked("auto_sparkling_water") || Checked("plan_sparkling_water");
        bool bento = Checked("auto_bento");
        bool passengerEnabled = !fixedMode && Checked("auto_passenger");
        bool skipsRecruitment = (int.TryParse(entries["passenger.max_flyers"].Text, out var flyers) && flyers == 0) ||
            (passenger["recruitment_city_ids"] is JsonArray && !RecruitmentCities().Any());
        var required = new Dictionary<string, bool>
        {
            ["fatigue"] = water || bento || Checked("use_fatigue_medicine"),
            ["sparkling_water"] = water,
            ["bento_count"] = bento,
            ["carriages"] = passengerEnabled,
            ["passenger"] = passengerEnabled && !skipsRecruitment,
        };
        foreach (var (key, check) in startupRefreshChecks)
        {
            bool locked = required.GetValueOrDefault(key);
            check.IsChecked = startupRefresh.Contains(key) || locked;
            check.IsEnabled = !locked;
            check.ToolTip = locked ? "当前功能需要读取此信息。" : "勾选后，每次正式货运都会读取此信息。";
        }
    }

    internal static bool HasStartupProfileRefresh(JsonObject? inputs) =>
        Flag(inputs?["auto_sparkling_water"]) || Flag(inputs?["plan_sparkling_water"]) ||
        Flag(inputs?["auto_bento"]) || Flag(inputs?["use_fatigue_medicine"]) ||
        Keys(inputs?["startup_refresh"]).Any(key => StartupProfileFields.Any(field => field.Key == key));

    private void BuildRecovery(StackPanel panel)
    {
        panel.Children.Add(Label("交易后恢复", true));
        AddRecovery("auto_sparkling_water", "自动喝气泡水", "sparkling_water", waterPanel);
        AddRecovery("auto_bento", "自动吃便当", "bento", bentoPanel);
        var checks = new WrapPanel();
        foreach (var choice in BentoTypes)
        {
            var check = Check(choice.Label);
            check.Tag = choice.Key;
            check.Margin = new Thickness(0, 4, 12, 4);
            check.Click += (_, _) =>
            {
                if (check.IsChecked == true) bentos.Add(choice);
                else bentos.Remove(choice);
                RefreshList(bentoPriority, bentos);
                Edited();
            };
            checks.Children.Add(check);
        }
        bentoPanel.Children.Add(checks);
        bentoPanel.Children.Add(bentoPriority);
        var buttons = new WrapPanel();
        buttons.Children.Add(Button("上移", () => MoveBento(-1)));
        buttons.Children.Add(Button("下移", () => MoveBento(1)));
        bentoPanel.Children.Add(buttons);
        bentoPanel.Children.Add(bentoStatus);
        AddRecovery("use_fatigue_medicine", "自动使用疲劳药", "fatigue_medicine", medicinePanel);
        Number(medicinePanel, "medicine.lollipop", "提神棒棒糖上限", 0, 100000, 0);
        Number(medicinePanel, "medicine.gum", "提神口香糖上限", 0, 100000, 0);
        Number(medicinePanel, "medicine.cactus", "仙人掌提神跳糖上限", 0, 100000, 0);

        void AddRecovery(string key, string label, string prefix, StackPanel content)
        {
            Toggle(panel, key, label);
            panel.Children.Add(content);
            Number(content, prefix + "_start_threshold", "启动阈值", 0, int.MaxValue, null);
            Number(content, prefix + "_stop_threshold", "停止下限", 0, int.MaxValue, null);
        }
    }

    private void MoveBento(int offset)
    {
        var index = bentoPriority.SelectedIndex;
        if (index >= 0 && index + offset >= 0 && index + offset < bentos.Count)
            Move(bentos, bentoPriority, index, index + offset);
    }

    private void Move(List<Choice> values, ListBox list, int from, int to)
    {
        if (!editingEnabled || !IsEnabled || from < 0 || from >= values.Count || to < 0 || to >= values.Count) return;
        var item = values[from];
        values.RemoveAt(from);
        values.Insert(to, item);
        RefreshList(list, values, to);
        Edited();
    }

    private static void RefreshList(ListBox list, List<Choice> values, int selected = -1)
    {
        list.ItemsSource = values.ToArray();
        list.SelectedIndex = selected;
        if (list.SelectedItem is { } item) list.ScrollIntoView(item);
    }

    private void ModeChanged()
    {
        if (applying || !ready) return;
        UpdateStartCities();
        Edited();
        if (pointerNavigation) SurfaceMotion.Reveal(Fixed ? fixedPanel : freePanel);
    }

    private string Selection(string key) => combos[key].SelectedValue as string ?? "";
    private bool Checked(string key) => switches.TryGetValue(key, out var control) && control.IsChecked == true;
    private bool Fixed => Text(bindings["trade_mode"].Collect()) == "fixed";
    private bool Jiaozi => !Fixed && Selection("profit_objective") == "jiaozi";

    private HashSet<string> PlanningCities()
    {
        var selected = Keys(draft["available_city_ids"]).ToHashSet();
        if (Jiaozi) selected.Add("21");
        return selected;
    }

    private IEnumerable<string> RecruitmentCities() =>
        Keys(passenger["recruitment_city_ids"]).Where(id => Jiaozi || id != "21");

    private void UpdateStartCities(string? current = null)
    {
        if (!preview) return;
        current ??= startCity.SelectedValue as string ?? "";
        var selected = PlanningCities();
        var options = new List<Choice> { new("", "请选择起始城市") };
        options.AddRange(Cities.Where(x => Fixed ? x.Key != "21" : selected.Contains(x.Key)));
        if (options.All(x => x.Key != current) && Cities.FirstOrDefault(x => x.Key == current) is { } previous)
            options.Add(previous with { Label = previous.Label + "（未参与规划）" });
        startCity.ItemsSource = options;
        startCity.SelectedValue = current;
        if (startCity.SelectedIndex < 0) startCity.SelectedIndex = 0;
    }

    private void Edited()
    {
        if (applying || !ready) return;
        RefreshControls();
        try
        {
            HasUnsavedChanges = !JsonNode.DeepEquals(CollectDraft(), savedDraft) ||
                !JsonNode.DeepEquals(CollectMarket(), MarketSnapshot());
        }
        catch (InvalidOperationException) { HasUnsavedChanges = true; }
        Changed?.Invoke();
    }

    private JsonObject MarketSnapshot()
    {
        var saved = new JsonObject();
        foreach (var key in MarketKeys) saved[key] = market[key]?.DeepClone();
        return saved;
    }

    private void Edited(string key)
    {
        if (!applying && ready && key == "profit_objective") UpdateStartCities();
        if (!applying && ready && MarketKeys.Contains(key))
        {
            marketTimer.Stop();
            marketTimer.Start();
        }
        Edited();
    }

    private void RefreshControls()
    {
        bool fixedMode = Fixed;
        bool jiaozi = Jiaozi;
        ShowRow("profit_objective", !fixedMode);
        Visible(jiaoziPanel, jiaozi);
        returnHint.Text = allowEmptyReturn.IsChecked == true
            ? "可空返或带货返程，优先保留交子。"
            : "每次离开武林源都须带货，优先选折算后净利润最高的货单。无盈利货单时不发车。";
        Visible(freePanel, !fixedMode);
        Visible(fixedPanel, fixedMode);
        modeHint.Text = fixedMode ? "按指定站序逐段规划。" : jiaozi
            ? "普通城进货，在武林源卖出。返程花费的交子会从本趟收益中扣除。"
            : "每段结束后，根据剩余疲劳和传单重新选路。";
        var pool = Object(draft["carriage_pool"]);
        var limits = pool.Select(item => item.Value is JsonObject split
            ? (Name: item.Key, Unload: Int(split["mounted"]), Install: Int(split["reserve"]))
            : (Name: item.Key, Unload: Int(item.Value), Install: Int(item.Value)));
        var allowed = string.Join("、", limits.Where(item => item.Unload > 0 || item.Install > 0)
            .Select(item => $"{item.Name}（卸 {item.Unload} / 装 {item.Install}）"));
        carriageHint.Text = pool.Count == 0 ? "开启盘点时按实物库存调度" : allowed.Length == 0 ? "禁止调度" : allowed;
        routeSummary.Text = RouteSummary(includeMode: false);
        var fixedEnd = Text(draft["fixed_end_city_id"]);
        Choice[] fixedEndOptions = [new("", "由程序自动选择"), .. fixedRoute.DistinctBy(city => city.Key)];
        refreshingFixedEndCity = true;
        if (fixedEndCity.ItemsSource is not IEnumerable<Choice> previous || !previous.SequenceEqual(fixedEndOptions))
            fixedEndCity.ItemsSource = fixedEndOptions;
        if (fixedEndCity.SelectedValue as string != fixedEnd) fixedEndCity.SelectedValue = fixedEnd;
        refreshingFixedEndCity = false;
        routeHint.Text = fixedEnd.Length != 0
            ? (fixedEndOptions.Any(city => city.Key == fixedEnd)
                ? $"终点为{CityName(fixedEnd)}，仅追加仍能到达该城的行程。"
                : "原终点已移出固定线路，请重新选择终点。")
            : fixedRoute.Count < 2 ? "至少选择两个城市。" : fixedRoute[0] == fixedRoute[^1]
                ? "闭环，可循环；允许最后部分圈，末站清仓。" : "开放线路，走完结束；不自动追加返程。";
        var cities = PlanningCities();
        cityHint.Text = jiaozi ? $"武林源已加入 · 已选 {cities.Count - 1} 座供货城" :
            $"已选 {cities.Count} / {Cities.Count(city => city.Key != "21")} 城";
        endHint.Text = draft["required_end_city_ids"] == null ? (jiaozi ? "默认留在武林源。如需最后一程返程，请指定普通城。" : "由程序自动选择") :
            string.Join("、", Keys(draft["required_end_city_ids"]).Select(CityName).DefaultIfEmpty("请选择终点"));
        var arrivals = Object(draft["required_arrivals"]);
        arrivalHint.Text = arrivals.Count == 0 ? "最低到达次数不限" :
            $"最低到达次数 · {string.Join("、", arrivals.Select(x => $"{CityName(x.Key)} {Text(x.Value)} 次"))}";
        var conflicts = arrivals.Select(x => x.Key).Where(x => !cities.Contains(x)).Select(CityName).ToArray();
        if (conflicts.Length > 0)
            arrivalHint.Text += $" · {string.Join("、", conflicts)}未参与规划";
        arrivalHint.SetResourceReference(TextBlock.ForegroundProperty, conflicts.Length > 0 ? "WarningBrush" : "CaptionBrush");
        Visible(switches["ignore_unmet_arrivals"], arrivals.Count > 0);
        Visible(switches["target_profit_enabled"], !jiaozi);
        ShowRow("target_profit", !jiaozi && Checked("target_profit_enabled"));
        var usage = Selection("book_usage");
        ShowRow("finite_book_budget", usage == "finite");
        ShowRow("book_policy", usage != "none");
        ShowRow("book_limit_per_stop", usage != "none");
        ShowRow("book_profit_threshold", !jiaozi && usage != "none" && Selection("book_policy") == "profit");
        ShowRow("book_min_jiaozi_gain", jiaozi && usage != "none");
        ShowRow("book_waste_limit", usage != "none" && Selection("book_policy") == "fill");
        ShowRow("negotiation_max_attempts", Selection("negotiation_policy") != "disabled");
        entries["market_proxy_port"].IsEnabled = Selection("market_proxy_mode") == "manual";
        switches["auto_passenger"].IsEnabled = !fixedMode;
        Visible(fixedPassengerHint, fixedMode);
        Visible(passengerPanel, !fixedMode && Checked("auto_passenger"));
        SyncStartupRefresh(fixedMode);
        if (recruitButton != null)
            recruitButton.Content = passenger["recruitment_city_ids"] == null ? "全部站点" : $"已选 {RecruitmentCities().Count()} 站";
        if (unlockButton != null)
        {
            var unlocks = Object(draft["product_unlocks"]);
            unlockButton.Content = Text(unlocks["mode"]) == "only"
                ? $"编辑 · 已解锁 {Keys(unlocks["product_ids"]).Count()} 种" : "编辑 · 全部解锁";
        }
        if (prestigeButton != null)
            prestigeButton.Content = $"编辑 · 默认声望 {Int(Object(draft["city_prestige"])["default"], 20)}";
        if (preview) return;
        rows["cape_island_actions"].IsEnabled = Checked("auto_cape_island_investment");
        ShowRow("auto_pickup_interval_sec", Checked("auto_pickup"));
        Visible(trailerPanel, Checked("auto_trailer"));
        Visible(investmentHint, jiaozi);
        Visible(switches["auto_cape_island_investment"], !jiaozi);
        ShowRow("cape_island_actions", !jiaozi);
        Visible(switches["auto_trade_goods_investment"], !jiaozi);
        Visible(switches["auto_black_moon_local_purchase"], !jiaozi);
        ShowRow("black_moon_purchase_table", !jiaozi);
        ShowRow("trade_goods_investment_mode", !jiaozi && Checked("auto_trade_goods_investment"));
        Visible(waterPanel, Checked("auto_sparkling_water"));
        Visible(bentoPanel, Checked("auto_bento"));
        Visible(medicinePanel, Checked("use_fatigue_medicine"));
        foreach (var check in bentoPanel.Children.OfType<WrapPanel>().First().Children.OfType<CheckBox>())
            check.IsChecked = bentos.Any(x => x.Key == (string)check.Tag);
        bentoStatus.Text = bentos.Count == 0 ? "请选择便当类型。" : string.Join(" → ", bentos.Select(x => x.Label));
        if (blackMoonButton != null)
            blackMoonButton.Content = $"选择商品（已选 {Object(draft["black_moon_purchase_table"]).Count(x => Flag(x.Value))} 种）";
    }

    private string RouteSummary(bool includeMode)
    {
        string path;
        if (Fixed)
        {
            path = fixedRoute.Count switch
            {
                0 => "未添加城市",
                <= 3 => string.Join(" → ", fixedRoute.Select(city => city.Label)),
                _ => $"{fixedRoute[0].Label} → {fixedRoute[1].Label} → … → {fixedRoute[^1].Label}（{fixedRoute.Count} 站）"
            };
        }
        else if (Jiaozi) path = $"交子优先 · {PlanningCities().Count - 1} 城供货 · {(allowEmptyReturn.IsChecked == true ? "允许空返" : "须带货返程")}";
        else path = $"{Keys(draft["available_city_ids"]).Count()} 城参与规划";
        string budget;
        try { budget = $"疲劳预算 {Int(bindings["fatigue_budget"].Collect()):N0}"; }
        catch (InvalidOperationException) { budget = "疲劳预算待修正"; }
        var mode = includeMode ? (Fixed ? "固定线路 · " : "不定线路 · ") : "";
        var passengerNote = includeMode && !Fixed && Checked("auto_passenger") ? " · 附加客运" : "";
        var islandNote = "";
        if (includeMode && !preview && !Jiaozi && Checked("auto_cape_island_investment"))
        {
            var actions = string.Join("、", SelectedIslandActions().Select(action => action.Label));
            islandNote = actions.Length == 0 ? " · 蜃息岛未选操作" : $" · 蜃息岛：{actions}";
        }
        return $"{mode}{path} · {budget}{passengerNote}{islandNote}";
    }

    private IEnumerable<CapeIslandAction> SelectedIslandActions() =>
        CapeIslandAction.Ordered.Where(action => islandChecks[action.Key].IsChecked == true);

    private void ShowRow(string key, bool visible) => Visible(rows[key], visible);

    private void ShowNotice(string text)
    {
        Notice.Text = text;
        Visible(Notice, text.Length > 0);
    }

    private static string CityName(string id) => Cities.FirstOrDefault(x => x.Key == id)?.Label ?? id;

    private void Toggle(Panel parent, string key, string title)
    {
        var check = Check(title);
        switches.Add(key, check);
        parent.Children.Add(check);
        var defaultValue = key is "auto_cape_island_investment" or "auto_rubbish_recycling";
        bindings.Add(key, new(n => check.IsChecked = Flag(n, defaultValue), () => JsonValue.Create(check.IsChecked == true)));
        check.Click += async (_, _) =>
        {
            Edited();
            if (!ready || key is not ("auto_black_moon_local_purchase" or "require_rubbish_recycling" or "plan_sparkling_water" or
                "ignore_unmet_arrivals" or "auto_passenger" or "auto_sparkling_water" or "auto_bento" or "auto_pickup" or "auto_escort")) return;
            try
            {
                if (key == "auto_black_moon_local_purchase" && check.IsChecked == true)
                    _ = Catalog(session, "black_moon_local_shop_catalog.json");
                await CommitPatch(new JsonObject { [key] = check.IsChecked == true });
            }
            catch (Exception ex)
            {
                if (key == "auto_black_moon_local_purchase") check.IsChecked = Flag(draft[key]);
                Error(this, "货运参数未保存", ex);
                Edited();
            }
        };
    }

    private void Select(Panel parent, string key, string title, params (string, string)[] choices)
    {
        var combo = Combo(choices);
        combos.Add(key, combo);
        rows.Add(key, Row(parent, title, combo));
        bindings.Add(key, new(n =>
        {
            combo.SelectedValue = Text(n);
            if (combo.SelectedIndex < 0) combo.SelectedIndex = 0;
        }, () => JsonValue.Create(combo.SelectedValue as string ?? choices[0].Item1)));
        combo.SelectionChanged += (_, _) => Edited(key);
    }

    private TextBox AddEntry(Panel parent, string key, string title)
    {
        var field = Field();
        entries.Add(key, field);
        rows.Add(key, Row(parent, title, field));
        field.TextChanged += (_, _) => Edited(key);
        return field;
    }

    private void Number(Panel parent, string key, string title, decimal min, decimal max, decimal? fallback,
        int places = 0, int scale = 1, bool fractionalResult = false)
    {
        var field = AddEntry(parent, key, title);
        var format = places == 0 ? "0" : "0." + new string('#', places);
        bindings.Add(key, new(n =>
        {
            decimal? value = decimal.TryParse(Text(n), NumberStyles.Number, Invariant, out var parsed)
                ? parsed / scale : fallback;
            if (key == "arrival_timeout_seconds" && value is { } minutes)
                value = Math.Clamp(decimal.Ceiling(minutes), min, max);
            field.Text = value?.ToString(format, Invariant) ?? "";
        }, () =>
        {
            var raw = field.Text.Trim();
            if (raw.Length == 0 && fallback == null) return null;
            var number = ParseNumber(raw, title, min, max, places);
            if (fractionalResult) return JsonValue.Create(number);
            return JsonValue.Create(decimal.ToInt64(number * scale));
        }));
        if (key.StartsWith("passenger.", StringComparison.Ordinal))
        {
            field.LostKeyboardFocus += async (_, _) =>
            {
                if (!ready || applying || !IsEnabled) return;
                try
                {
                    var updated = CollectPassengerOptions();
                    if (JsonNode.DeepEquals(updated, passenger)) return;
                    await CommitPatch(new JsonObject { ["passenger_options"] = updated });
                    passenger = Object(draft["passenger_options"]);
                }
                catch (Exception ex) { ShowNotice(ex.Message); }
            };
        }
        else if (key == "auto_pickup_interval_sec")
        {
            field.LostKeyboardFocus += async (_, _) =>
            {
                if (!ready || applying || !IsEnabled) return;
                try
                {
                    var current = bindings[key].Collect();
                    if (!JsonNode.DeepEquals(current, draft[key])) await CommitPatch(new JsonObject { [key] = current });
                }
                catch (Exception ex) { ShowNotice(ex.Message); }
            };
        }
    }

    private static decimal ParseNumber(string raw, string title, decimal min, decimal max, int places)
    {
        var shape = places == 0 ? @"^[+]?[0-9]+$" : $@"^[+]?(?:[0-9]+(?:\.[0-9]{{1,{places}}})?|\.[0-9]{{1,{places}}})$";
        if (!Regex.IsMatch(raw, shape) || !decimal.TryParse(raw, NumberStyles.AllowLeadingSign | NumberStyles.AllowDecimalPoint,
                Invariant, out var value) || value < min || value > max)
            throw new InvalidOperationException($"{title}须填写 {min.ToString(Invariant)} 至 {max.ToString(Invariant)} 的有效数值。");
        return value;
    }

    private void Rates(Panel parent, string key, string label)
    {
        var field = AddEntry(parent, key, label);
        bindings[key] = new(n => field.Text = n == null ? "50%" :
            string.Join(", ", (n as JsonArray ?? new()).Select(x => (Int(x) / 100m).ToString("0.##", Invariant) + "%")),
            () =>
            {
                var parts = field.Text.Split([',', '，'], StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries);
                if (parts.Length == 0) throw new InvalidOperationException($"{label}至少需要一个值。");
                return new JsonArray(parts.Select(x => (JsonNode?)JsonValue.Create(
                    decimal.ToInt64(ParseNumber(x.TrimEnd('%', '％').TrimEnd(), label, 0, 100, 2) * 100))).ToArray());
            });
    }
}
