using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using static Aura.Wpf.IndependentUi;

namespace Aura.Wpf;

public partial class ToolsView
{
    private static readonly Dictionary<string, string> TradePlanningLabels = new()
    {
        ["ok"] = "可执行", ["planned"] = "可执行", ["no_plan"] = "无可行方案",
        ["no_positive_profit_route"] = "无可行方案", ["target_unreachable"] = "目标不可达",
        ["fixed_route_infeasible"] = "固定线路不可行", ["arrival_requirements_unmet"] = "指定到达次数无法满足",
        ["rubbish_recycling_unreachable"] = "无法安排垃圾回收"
    };
    private static readonly Dictionary<string, string> TradeStopLabels = new()
    {
        ["fatigue_budget"] = "剩余疲劳不足以继续完成交易及行车，在当前站结束。",
        ["no_further_trade_within_budget"] = "预算内没有后续盈利交易，结束路线。",
        ["no_profitable_route"] = "当前规划参数下无可执行路线。",
        ["start_city_not_on_fixed_route"] = "当前城市不在固定线路上。"
    };

    private FreightEditor _freight = null!;
    private StackPanel _tradeRouteContent = null!;
    private TreeView _tradeRoute = null!;
    private TextBlock _tradeNotice = null!;
    private Button _tradeReload = null!;
    private bool _freightLoading;
    private bool _freightInputsValid;
    private JsonObject? _tradeResultInputs;
    private Dictionary<string, string>? _tradeCityNames;

    private ToolPage BuildTrade()
    {
        _freight = new FreightEditor(_session, preview: true);
        var shell = new DockPanel();
        var header = Stack();
        var commands = Buttons();
        commands.Children.Add(Button("返回货运流程", () => _session.Go("trade")));
        _tradeNotice = Caption();
        AutomationProperties.SetLiveSetting(_tradeNotice, AutomationLiveSetting.Polite);
        header.Children.Add(commands);
        header.Children.Add(_tradeNotice);
        _tradeReload = AsyncButton("重新读取规划参数", LoadFreightAsync);
        _tradeReload.Visibility = Visibility.Collapsed;
        commands.Children.Add(_tradeReload);
        DockPanel.SetDock(header, Dock.Top);
        shell.Children.Add(header);
        shell.Children.Add(_freight);

        _tradeRouteContent = Stack();
        _tradeRouteContent.Visibility = Visibility.Collapsed;
        _tradeRouteContent.Children.Add(Heading("方案路线"));
        _tradeRouteContent.Children.Add(Caption("预计收支已计入买入税与卖出利润税。展开路段查看计划采购与结算。"));
        _tradeRoute = new TreeView
        {
            MinHeight = 75, MaxHeight = 500,
            HorizontalContentAlignment = HorizontalAlignment.Stretch,
            ToolTip = "展开任意路段查看计划买入的商品、数量及预计结算。"
        };
        AutomationProperties.SetName(_tradeRoute, "货运方案路线");
        ScrollViewer.SetHorizontalScrollBarVisibility(_tradeRoute, ScrollBarVisibility.Disabled);
        VirtualizingPanel.SetIsVirtualizing(_tradeRoute, true);
        VirtualizingPanel.SetVirtualizationMode(_tradeRoute, VirtualizationMode.Recycling);
        _tradeRouteContent.Children.Add(_tradeRoute);

        _freight.Changed += () =>
        {
            UpdateTradeActions();
            if (_tradeResultInputs is not null && !InputsMatchPreview())
                InvalidateTradePreview("规划参数已修改");
        };
        var action = new ToolAction("计算货运方案", TradeRef, "preview", _freight.CollectInputs, "正在获取商品价格……",
            BeforeRun: _freight.SaveAsync, Valid: () => _freight.IsReady && _freightInputsValid);
        return new ToolPage("货运试算", shell, action)
        {
            ResultContent = _ => _tradeRouteContent,
            SetEditable = enabled =>
            {
                _freight.IsEnabled = enabled;
                _tradeReload.IsEnabled = enabled && !_freightLoading;
            }
        };
    }

    private async Task LoadFreightAsync()
    {
        if (_freightLoading || _freight.IsReady)
            return;
        _freightLoading = true;
        _tradeReload.IsEnabled = false;
        SetTradeNotice("正在读取规划参数…", "CaptionBrush");
        try
        {
            await _freight.LoadAsync();
            _tradeReload.Visibility = Visibility.Collapsed;
            UpdateTradeActions();
        }
        catch (Exception error)
        {
            SetTradeNotice($"读取规划参数失败：{error.Message}", "ErrorBrush");
            _tradeReload.Visibility = Visibility.Visible;
        }
        finally
        {
            _freightLoading = false;
            _tradeReload.IsEnabled = CanEdit;
        }
    }

    private string TradeValidation()
    {
        try
        {
            _ = _freight.CollectInputs();
            return "";
        }
        catch (Exception error) when (error is InvalidOperationException or FormatException or ArgumentException or IOException or JsonException)
        {
            return error.Message;
        }
    }

    private void UpdateTradeActions()
    {
        var validation = TradeValidation();
        _freightInputsValid = validation.Length == 0;
        var report = _pages.GetValueOrDefault(Trade)?.CurrentReport;
        SetTradeNotice(First(validation, report?.State == "stale" ? "原方案已失效，请重新试算。" : ""), "WarningBrush");
        if (_selected == Trade)
            RefreshActions();
    }

    private bool InputsMatchPreview()
    {
        try { return JsonNode.DeepEquals(_tradeResultInputs, _freight.CollectInputs()); }
        catch (Exception error) when (error is InvalidOperationException or FormatException or ArgumentException or IOException or JsonException) { return false; }
    }

    private void InvalidateTradePreview(string reason)
    {
        if (_tradeResultInputs is null || !_pages.TryGetValue(Trade, out var page) || page.CurrentReport is not { } report)
            return;
        if (report.State != "stale")
        {
            var warning = $"{reason}，需要重新试算。原结果仅供参考。";
            page.SetReport(page.Action, report with
            {
                State = "stale", Headline = "需要重新试算",
                Reason = report.Reason.Length > 0 ? warning + Environment.NewLine + report.Reason : warning
            });
        }
        UpdateTradeActions();
        if (_selected == Trade)
            RefreshReport();
    }

    private void SetTradeNotice(string text, string brush)
    {
        _tradeNotice.Visibility = text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        _tradeNotice.SetResourceReference(TextBlock.ForegroundProperty, brush);
        LiveText(_tradeNotice, text);
    }

    private void BeginTrade()
    {
        _tradeResultInputs = null;
        SetTradeNotice("", "CaptionBrush");
        _tradeRouteContent.Visibility = Visibility.Collapsed;
        _tradeRoute.Items.Clear();
    }

    private Report? TradeProgress(ToolRun run, JsonObject progress)
    {
        if (Field(progress, "schema") != "resonance_pc.trade_progress.v1" &&
            !progress.ContainsKey("stage"))
            return null;
        var sequence = Int(progress["sequence"]);
        if (sequence is not null && sequence <= run.TradeSequence)
            return null;
        if (sequence is not null)
            run.TradeSequence = sequence.Value;

        var stage = Field(progress, "stage");
        var state = Field(progress, "state");
        var body = progress["data"] as JsonObject ?? new JsonObject();
        run.Observe(progress, replace: false);

        // The planning event publishes the solver summary and the adopted route
        // as siblings. A later progress event without a route must not erase it.
        if (stage == "market" && body["source"] is not null)
        {
            run.Progress["market_source"] = body["source"]?.DeepClone();
            run.Progress["market_fetched_at"] = body["fetched_at"]?.DeepClone();
            run.Progress["market_stale_reason"] = body["stale_reason"]?.DeepClone();
        }
        if (stage == "planning" && state == "completed")
        {
            var summary = body["summary"] as JsonObject ?? new JsonObject();
            Merge(run.Progress, summary);
            foreach (var key in new[] { "committed_segment", "provisional_route", "visit_offset" })
                if (body.ContainsKey(key)) run.Progress[key] = body[key]?.DeepClone();
            if (body["route"] is JsonArray legs)
                run.Progress["route"] = legs.DeepClone();
            if (body["reposition"] is JsonObject reposition)
                run.Progress["reposition"] = reposition.DeepClone();
            if (TradePlanIsAdopted(run.Progress))
                RenderTradeRoute(run.Progress);
        }

        foreach (var key in new[] { "sparkling_water_plan", "sparkling_water" })
            if (body[key] is JsonObject water) run.Progress[key] = water.DeepClone();
        var headline = stage switch
        {
            "market" when state == "completed" => MarketText(Field(run.Progress, "market_source")),
            "market" => "正在获取商品价格……",
            "planning" when state == "completed" && TradePlanIsAdopted(run.Progress) => "货运方案已计算",
            "planning" when state == "completed" => "本次未生成可执行路线",
            "planning" => "正在计算货运方案……",
            _ => First(Field(body, "message"), "正在试算……")
        };
        (string Label, double Done, double Total, string Unit)? meter = null;
        if (stage == "planning" && state is ("progress" or "running"))
        {
            if (Number(body["percent"]) is >= 0 and <= 100 and var percent)
                meter = ("求解进度", percent, 100, "%");
            else if (Int(body["current"]) is >= 0 and var current && Int(body["total"]) is > 0 and var total)
                meter = ("求解进度", current, total, "");
        }
        return new Report("running", headline,
            First(Field(body, "reason"), TradeMarketNotice(run.Progress)), TradeFacts(run.Progress, run.Inputs), Meter: meter);
    }

    private Report TradeResult(ToolRun run, JsonObject payload, string framework, string failureReason)
    {
        payload = (JsonObject)payload.DeepClone();
        foreach (var key in new[] { "sparkling_water_plan", "sparkling_water" })
            if (payload[key] == null && run.Progress[key] is JsonObject water) payload[key] = water.DeepClone();
        var status = Field(payload, "status");
        var cancelled = framework == "cancelled" || status == "cancelled";
        var failed = framework != "success" || status is "blocked" or "failed" or "error" or "timeout";
        var adopted = !cancelled && !failed && TradePlanIsAdopted(payload);
        var terminal = cancelled ? "cancelled" : adopted ? "success" : status == "blocked" ? "blocked" : failed ? "failed" : "no_plan";
        var title = terminal switch
        {
            "success" => "方案就绪", "cancelled" => "货运试算已停止",
            "blocked" => "货运试算已阻断", "failed" => "货运试算失败", _ => "无可执行路线"
        };
        var facts = TradeFacts(payload, run.Inputs);
        var notes = TradeNotes(payload);
        if (adopted && Field(payload, "formation_source") == "live_data_required")
            notes.Add("试算采用填写的开局货舱容量。正式运行开启盘点时，会根据列车和车库库存计算换厢。");
        if (!string.IsNullOrWhiteSpace(failureReason))
            notes.Insert(0, failureReason);
        var groups = TradeExtraDetails(payload);
        if (adopted)
        {
            RenderTradeRoute(payload);
            _tradeResultInputs = (JsonObject)run.Inputs.DeepClone();
        }
        else
        {
            _tradeRoute.Items.Clear();
            _tradeRouteContent.Visibility = Visibility.Collapsed;
            if (!cancelled && !failed && payload.Count > 0)
                _tradeResultInputs = (JsonObject)run.Inputs.DeepClone();
        }
        return new Report(terminal, title, string.Join(Environment.NewLine, notes.Distinct(StringComparer.Ordinal)), facts, groups);
    }

    private static bool TradePlanIsAdopted(JsonObject payload) =>
        (Field(payload, "planning_status") is "ok" or "planned"
            || (Field(payload, "planning_status").Length == 0 && Field(payload, "status") is ("success" or "planned" or "ok")))
        && Bool(payload["success"]) != false
        && AdoptedLegs(payload).Any();

    private static IEnumerable<JsonObject> AdoptedLegs(JsonObject payload) =>
        Objects(payload["adopted_legs"] ?? payload["route"]);

    private List<(string, string)> TradeFacts(JsonObject payload, JsonObject inputs)
    {
        var initial = payload["initial_city"];
        var city = First(Field(initial, "city_name"), Field(payload, "current_city"),
            Field(initial, "city_id"), initial is JsonValue ? Str(initial) : "", Field(inputs, "start_city_id"));
        var mode = First(Field(payload, "trade_mode"), Field(inputs, "trade_mode"));
        var status = Translate(Field(payload, "planning_status"), TradePlanningLabels);
        var result = new List<(string, string)>
        {
            ("试算起点", TradeCity(city)),
            ("线路模式", mode switch { "free" => "不定线路", "fixed" => "固定线路", _ => mode }),
            ("规划状态", status)
        };
        var source = Field(payload, "market_source");
        if (source.Length > 0)
            result.Add(("商品价格", MarketText(source)));
        result.AddRange(Fields(payload, ("snapshot_id", "行情快照"), ("market_fetched_at", "行情时间")));
        var jiaozi = FreightProgress.IsJiaozi(inputs) || FreightProgress.IsJiaozi(payload);
        var combined = payload["expected_combined_profit"];
        if (jiaozi)
        {
            result.Add(("收益偏好", "交子优先"));
            result.Add(("返程方式", Bool(inputs["allow_empty_return"]) == false ? "不允许空货舱返程" : "允许空货舱返程"));
            AddTradeNumbers(result, payload, ("expected_jiaozi_net", "预计交子净增"), ("expected_iron_net", "预计铁盟币净增"),
                ("expected_jiaozi_spent", "预计返程花费交子"), ("expected_iron_spent", "预计采购花费铁盟币"),
                ("expected_passenger_revenue", "预计客运收入（另计）"));
            if (Number(payload["expected_jiaozi_net"]) is { } net && net > 0 &&
                Number(payload["expected_iron_net"]) is { } iron && iron < 0)
                result.Add(("每交子净耗铁盟币", (-iron / net).ToString("#,0.00", CultureInfo.CurrentCulture)));
        }
        else
        {
            AddTradeNumbers(result, payload, ("expected_profit", combined != null ? "预计货运净收益" : "预计净收益"),
                ("expected_passenger_revenue", "预计客运收入"), ("expected_combined_profit", "预计客货合计"),
                ("average_book_profit", "每本进货书增量净收益"), ("book_incremental_profit", "进货书增量净收益"));
        }
        AddTradeNumbers(result, payload, ("expected_fatigue_used", "预计疲劳"),
            ("remaining_expected_fatigue", "预计剩余疲劳"), ("fatigue_budget", "疲劳预算"), ("books_used", "计划用书"),
            ("remaining_books", "剩余进货书"));
        var revenue = jiaozi ? payload["expected_jiaozi_net"] : combined ?? payload["expected_profit"];
        if (Number(revenue) is { } profit && Number(payload["expected_fatigue_used"]) is > 0 and var fatigue)
            result.Add((jiaozi ? "每点疲劳净增交子" : "每点疲劳净收益", (profit / fatigue).ToString("#,0.00", CultureInfo.CurrentCulture)));
        if (source.Length > 0 && revenue is null)
            result.Add((jiaozi ? "预计交子净增" : "预计净收益", "等待方案"));
        if (Bool(payload["book_budget_unlimited"]) == true)
            result.Add(("整趟用书额度", "不限"));
        else
            AddTradeNumbers(result, payload, ("book_budget", "整趟用书额度"));
        if (Int(payload["book_limit_per_stop"]) is > 0 and var perStop)
            result.Add(("单站用书上限", $"{perStop} 本"));
        if (payload["full_bargain_count"] is not null || payload["full_raise_count"] is not null)
            result.Add(("满协商次数", $"砍 {Display(payload["full_bargain_count"])} / 抬 {Display(payload["full_raise_count"])}"));
        if (FreightProgress.Formation(payload) is { Length: > 0 } formation) result.Add(("首段编组", formation));
        if (FreightProgress.PlannedWater(payload) is { Length: > 0 } water) result.Add(("气泡水", water));

        var path = Entries(payload["city_path"]).Select(Str).Where(name => name.Length > 0).ToArray();
        var route = AdoptedLegs(payload).ToArray();
        if (TradePlanIsAdopted(payload))
        {
            result.Add(("预计路线", $"{route.Length} 段 / {route.Length + 1} 站"));
            if (path.Length == 0 && route.Length > 0)
                path = new[] { LegCity(route[0], "from") }.Concat(route.Select(leg => LegCity(leg, "to"))).ToArray();
            result.Add(("方案路径", string.Join(" → ", path)));
        }
        return result;
    }

    private static void AddTradeNumbers(List<(string, string)> rows, JsonNode? data, params (string Key, string Label)[] items)
    {
        foreach (var (key, label) in items)
            if (Get(data, key) is { } value)
                rows.Add((label, NumericText(value)));
    }

    private static List<string> TradeNotes(JsonObject payload)
    {
        var notes = new List<string>();
        var market = TradeMarketNotice(payload);
        if (market.Length > 0)
            notes.Add(market);
        if (FreightProgress.EstimateNote(payload) is { Length: > 0 } estimate) notes.Add(estimate);
        if (FreightProgress.IsJiaozi(payload))
            notes.Add("交子净增已扣除返程采购，客运另计。金额按行情估算，实际收支可能超出预算。");
        var planning = Field(payload, "planning_status");
        if (planning == "target_unreachable")
            notes.Add("指定收益不可达。诊断数值仅用于定位收益缺口。");
        if (planning == "rubbish_recycling_unreachable")
            notes.Add("疲劳预算内无法安排垃圾回收站。");
        var reason = First(Field(payload, "reason"), Field(payload, "stop_reason"));
        if (reason.Length > 0)
            notes.Add(FreightProgress.IsJiaozi(payload) && FreightProgress.RuntimeText(reason) is { Length: > 0 } message
                ? message : Translate(reason, TradeStopLabels));
        if (payload["error"] is JsonObject error)
            notes.Add(string.Join("：", new[] { Field(error, "code"), Field(error, "message") }.Where(value => value.Length > 0)));
        var arrivalMessage = Field(payload["arrival_requirements"], "message");
        if (arrivalMessage.Length > 0)
            notes.Add(arrivalMessage);
        notes.AddRange(Entries(payload["warnings"]).Select(Str).Where(warning => warning.Length > 0)
            .Select(warning => "警告：" + warning));
        return notes.Where(note => note.Length > 0).ToList();
    }

    private List<DetailGroup> TradeExtraDetails(JsonObject payload)
    {
        var groups = new List<DetailGroup>();
        var goals = new List<(string, string)>();
        if (FreightProgress.IsJiaozi(payload))
        {
            AddTradeNumbers(goals, payload, ("target_jiaozi", "目标净增交子"), ("jiaozi_target_gap", "预计交子缺口"),
                ("iron_purchase_limit", "铁盟币采购预算"), ("opening_jiaozi_allowance", "可用开局交子"));
            if (payload["target_jiaozi"] != null && Bool(payload["jiaozi_target_reached"]) is { } reached)
                goals.Add(("交子目标", reached ? "预计达标" : "预计未达标"));
        }
        else
        {
            AddTradeNumbers(goals, payload, ("target_profit", "目标收益"), ("target_gap", "收益缺口"),
                ("maximum_reachable_profit", "最高可达收益"), ("completed_circuits", "完整圈数"),
                ("partial_circuit_legs", "尾圈路段数"));
            if (Bool(payload["target_reached"]) is { } reached)
                goals.Add(("能否达到收益目标", reached ? "可达" : "不可达"));
        }
        AddTradeNumbers(goals, payload, ("route_expected_fatigue", "线路预计疲劳"));
        var terminal = First(Field(payload, "selected_end_city_name"), TradeCity(Field(payload, "termination_city_id")));
        if (terminal.Length > 0)
            goals.Add(("预计结束城市", terminal));
        var reposition = payload["reposition"];
        if (Bool(Get(reposition, "required")) == true)
            AddTradeNumbers(goals, reposition, ("expected_fatigue", "前往线路起点的预计疲劳"));
        if (Field(payload["rubbish_recycling_plan"], "city_name") is { Length: > 0 } rubbish)
            goals.Add(("计划回收站", rubbish));
        if (Get(payload["arrival_requirements"], "required") is JsonObject arrivals)
        {
            var details = payload["arrival_requirements"];
            foreach (var (city, needed) in arrivals)
            {
                var name = First(Field(Get(details, "city_names"), city), TradeCity(city));
                var planned = Int(Get(Get(details, "planned"), city)) ?? 0;
                goals.Add((name, $"要求至少 {Display(needed)} 次，计划 {planned} 次"));
            }
        }
        if (goals.Count > 0)
            groups.Add(new DetailGroup("规划约束", goals));

        if (payload["passenger"] is JsonObject passenger && Bool(passenger["enabled"]) != false)
        {
            var values = new List<(string, string)>();
            if (passenger.ContainsKey("max_flyers"))
                values.Add(("本趟传单上限", passenger["max_flyers"] is { } cap ? $"{NumericText(cap)} 张" : "按客运等级自动计算"));
            AddTradeNumbers(values, passenger, ("min_trip_revenue", "单次收益下限"),
                ("expected_flyers_used", "预计消耗传单"), ("expected_revenue", "客运预计收入"));
            var reason = Field(passenger, "stop_reason") switch
            {
                "live_data_required" => "正式运行时读取客舱和传单库存，再安排附加客运",
                "zero_flyer_target" => "本趟传单额度为零",
                "no_recruitment_stations" => "未选择揽客站",
                var raw => raw
            };
            if (reason.Length > 0)
                values.Add(("客运安排", reason));
            foreach (var trip in Objects(passenger["trips"] ?? passenger["planned_trips"]))
            {
                var from = First(Field(trip, "from_city"), TradeCity(Field(trip, "from_city_id")));
                var to = First(Field(trip, "to_city"), TradeCity(Field(trip, "to_city_id")));
                values.Add(($"{from} → {to}", $"预计消耗传单 {Display(trip["expected_flyers_used"])} 张，预计收入 {NumericText(trip["expected_revenue"])}"));
            }
            groups.Add(new DetailGroup("附加客运", values));
        }
        return groups;
    }

    private void RenderTradeRoute(JsonObject result)
    {
        _tradeRoute.Items.Clear();
        var reposition = Objects(result["reposition_route"] ?? Get(result["reposition"], "route"));
        var index = 0;
        foreach (var leg in reposition)
            AddLeg(leg, $"定位 {++index}", Int(result["book_limit_per_stop"]));
        index = 0;
        foreach (var leg in AdoptedLegs(result))
        {
            var scope = FreightProgress.LegScope(result, index, preview: true);
            AddLeg(leg, $"{(scope.Length > 0 ? scope + " · " : "")}{++index}.", Int(result["book_limit_per_stop"]));
        }
        _tradeRouteContent.Visibility = _tradeRoute.Items.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    private void AddLeg(JsonObject leg, string index, int? perStop)
    {
        var from = LegCity(leg, "from");
        var to = LegCity(leg, "to");
        var buys = Objects(leg["buys"] ?? leg["goods"]).ToArray();
        var productNames = buys.Select(buy =>
        {
            var name = First(Field(buy, "product_name"), Field(buy, "name"), Field(buy, "product_id"));
            var quantity = Field(buy, "quantity");
            return quantity.Length > 0 ? $"{name} × {quantity}" : name;
        }).Where(name => name.Length > 0).ToArray();
        if (productNames.Length == 0)
            productNames = Entries(leg["buy_products"]).Select(Str).Where(name => name.Length > 0).ToArray();
        var products = productNames.Length > 0 ? string.Join("、", productNames)
            : Field(leg, "selection_reason") == "no_profitable_products_transition" ? "无盈利商品导航" : "仅迁移";
        var jiaozi = FreightProgress.IsJiaozi(leg);
        var summary = new List<string>();
        if (jiaozi) summary.Add(FreightProgress.JiaoziLegLabel(leg, productNames.Length > 0));
        if (!jiaozi || productNames.Length > 0) summary.Add(products);
        if (leg["expected_fatigue_cost"] is { } fatigue)
            summary.Add("疲劳 " + NumericText(fatigue));
        if (leg["books_used"] is { } books)
            summary.Add("用书 " + NumericText(books));
        if (jiaozi) summary.Add(FreightProgress.JiaoziBalance(leg));
        else if (leg["expected_profit"] is { } profit)
            summary.Add("净收益 " + NumericText(profit));
        var header = Stack();
        header.Children.Add(Text($"{index} {from} → {to}", true));
        header.Children.Add(Text(string.Join("  ·  ", summary)));
        var branch = new TreeViewItem { Header = header, ToolTip = $"{from} → {to}" };
        branch.Items.Add(new TreeViewItem());
        branch.Expanded += (_, args) =>
        {
            if (ReferenceEquals(args.OriginalSource, branch) && branch.Items[0] is TreeViewItem { Header: null })
            {
                branch.Items.Clear();
                branch.Items.Add(new TreeViewItem { Header = LegDetails(leg, buys, productNames, perStop) });
            }
        };
        _tradeRoute.Items.Add(branch);
    }

    private static FrameworkElement LegDetails(JsonObject leg, JsonObject[] buys, string[] productNames, int? perStop)
    {
        var panel = Stack();
        var jiaozi = FreightProgress.IsJiaozi(leg);
        if (jiaozi && buys.Length > 0)
            panel.Children.Add(Table(["计划买入商品", "数量"], buys.Select(buy => new[]
            {
                First(Field(buy, "product_name"), Field(buy, "name"), Field(buy, "product_id"), "—"),
                NumericText(buy["quantity"])
            }), 240));
        else if (buys.Length > 0)
        {
            panel.Children.Add(Table(["计划买入商品", "数量", "预计单位收益"], buys.Select(buy => new[]
            {
                First(Field(buy, "product_name"), Field(buy, "name"), Field(buy, "product_id"), "—"),
                NumericText(buy["quantity"]), NumericText(buy["expected_unit_profit"])
            }), 240));
        }
        else if (productNames.Length > 0)
            panel.Children.Add(Text("计划买入：" + string.Join("、", productNames)));

        var info = new List<(string, string)>();
        var buyReason = Field(leg, "purchase_reason") switch
        {
            "base_stock_without_books" => "购买基础库存中的盈利商品",
            "planned_book_allocation" => "按整趟用书分配购买盈利商品", _ => ""
        };
        if (!jiaozi && buyReason.Length > 0)
            info.Add(("买入安排", buyReason));
        if (leg["cargo_capacity"] is not null && leg["loaded_quantity"] is not null)
            info.Add(("计划装载", $"{NumericText(leg["loaded_quantity"])} / {NumericText(leg["cargo_capacity"])}"));
        if (leg.ContainsKey("remaining_book_budget_before") && leg.ContainsKey("remaining_book_budget_after"))
            info.Add(("整趟剩余用书额度", leg["remaining_book_budget_before"] is null ? "无限"
                : $"{NumericText(leg["remaining_book_budget_before"])} → {NumericText(leg["remaining_book_budget_after"])} 本"));
        if (Bool(leg["is_full_load"]) == false && productNames.Length > 0)
        {
            var stopReason = Field(leg, "book_stop_reason") switch
            {
                "per_stop_book_limit" when perStop is > 0 && Int(leg["books_used"]) == perStop => "已达单站用书上限",
                "total_book_budget" => "整趟用书额度不足",
                "book_waste_limit" => "再用一本会超过浪费上限",
                "global_book_allocation" => "用书按整趟总额度分配",
                "return_without_books" => "武林源返程按可用交子选货，不用进货书",
                "whole_row_load" => "按整行商品选货，优先满足交子目标和采购预算",
                _ => ""
            };
            if (stopReason.Length > 0)
                info.Add(("未满仓", stopReason));
        }
        var negotiations = new List<string>();
        if (Bool(leg["bargain_to_cap"]) == true)
            negotiations.Add("买入砍价");
        if (Bool(leg["raise_to_cap"]) == true)
            negotiations.Add("到站抬价");
        if (negotiations.Count > 0)
            info.Add(("协商", string.Join(" / ", negotiations)));
        AddTradeNumbers(info, leg, ("travel_fatigue", "行车疲劳"), ("expected_negotiation_fatigue", "预计协商疲劳"));
        Facts(panel, info);

        if (leg["settlement"] is JsonObject { Count: > 0 } settlement)
        {
            var totals = Stack();
            var buyCurrency = jiaozi ? (Field(leg, "from_city_id") == "21" ? "交子" : "铁盟币") : "";
            var sellCurrency = jiaozi ? (Field(leg, "to_city_id") == "21" ? "交子" : "铁盟币") : "";
            var lines = new List<(string, string)>
            {
                ("买入支出", $"{NumericText(settlement["buy_total"])}{buyCurrency}（含买入税 {NumericText(settlement["buy_tax"])}）"),
                ("卖出到账", $"{NumericText(settlement["sell_total"])}{sellCurrency}（扣卖出利润税 {NumericText(settlement["sell_tax"])}）"),
                ("计税利润", NumericText(settlement["taxable_profit"]) + sellCurrency)
            };
            if (!jiaozi) lines.Add(("预计净收益", NumericText(settlement["net_profit"])));
            Facts(totals, lines);
            panel.Children.Add(Group("预计结算", totals));
        }
        return panel;
    }

    private string LegCity(JsonObject leg, string direction) =>
        First(Field(leg, direction + "_city"), TradeCity(Field(leg, direction + "_city_id")), "—");

    private string TradeCity(string id)
    {
        if (id.Length == 0)
            return "";
        if (_tradeCityNames is null)
        {
            _tradeCityNames = new Dictionary<string, string>(StringComparer.Ordinal);
            try
            {
                foreach (var (key, value) in ReadCatalog(_session.RootPath, "data/meta/cities.json"))
                {
                    var name = value is JsonObject ? First(Field(value, "name"), Field(value, "city_name")) : Str(value);
                    if (name.Length > 0)
                        _tradeCityNames[key] = name;
                }
            }
            catch (Exception error) when (error is IOException or InvalidDataException or JsonException or UnauthorizedAccessException) { }
        }
        return _tradeCityNames.GetValueOrDefault(id, id);
    }

    private static string MarketText(string source) => source switch
    {
        "refresh" => "商品价格已更新",
        "fresh_cache" => "已复用刷新间隔内的商品价格",
        "fallback_cache" => "行情刷新失败，已使用历史快照",
        "mirror" or "mirror_fallback" => "已使用蜜瓜转接行情", _ => "商品价格已就绪"
    };

    private static string TradeMarketNotice(JsonObject market)
    {
        var source = Field(market, "market_source");
        var fetched = First(Field(market, "market_fetched_at"), "未知");
        return source switch
        {
            "mirror_fallback" => $"警告：科伦巴行情更新失败，已使用蜜瓜转接。\nVPS 抓取时间：{fetched}",
            "mirror" => $"已使用蜜瓜转接行情。\nVPS 抓取时间：{fetched}",
            "fallback_cache" => $"警告：行情刷新失败，本次使用历史行情。\n快照时间：{fetched}\n失败原因：{First(Field(market, "market_stale_reason"), "未提供")}",
            _ => ""
        };
    }
}
